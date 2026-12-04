"""Activity, record, and credit-entry administration API."""

from __future__ import annotations

from collections import defaultdict
import json
import math
import uuid
from typing import Any

from flask import Blueprint, g, jsonify, request
from sqlalchemy import func

from backend.auth.decorators import require_admin
from backend.extensions import db
from backend.models import (
    Activity,
    ActivityQuestionnaire,
    Category,
    Entry,
    QuestionnaireResponse,
    Record,
    Student,
)
from backend.services.batch_xlsx import ENTRY_HEADERS, list_value, read_rows, template_file
from backend.services.legacy_import import DATETIME_FORMAT
from backend.services.questionnaires import questionnaire_now
from backend.services.permissions import check_activity_edit_permission
from backend.services.session_allocation import checked_in_seats, prepare_write, session_config
from backend.services.ranking import active_rank_map, response_payload


admin_activities_bp = Blueprint("admin_activities", __name__)


def _error(message: str, status: int = 200, **extra):
    return jsonify({"success": False, "message": message, **extra}), status


def _number(value: Any):
    number = float(value)
    return int(number) if number.is_integer() else number


def _dt(value) -> str:
    return value.strftime(DATETIME_FORMAT) if value else ""


def _activity_payload(activity: Activity, identity: dict[str, Any]) -> dict[str, Any]:
    now = questionnaire_now()
    live = ActivityQuestionnaire.query.filter_by(activity_id=activity.activity_id).filter(
        ActivityQuestionnaire.start_time <= now, ActivityQuestionnaire.end_time >= now
    ).all()
    payload = {
        "activity_id": activity.activity_id,
        "name": activity.name,
        "categories": activity.categories,
        "records_count": len(activity.records),
        "department": activity.department,
        "created_by": activity.created_by or "",
        "allowed_editors": activity.allowed_editors,
        "has_questionnaire": bool(live),
        "questionnaire_start": _dt(min((q.start_time for q in live), default=None)),
        "questionnaire_end": _dt(max((q.end_time for q in live), default=None)),
        "max_participants": sum(q.max_participants for q in live) if all(q.max_participants for q in live) else 0,
        "can_edit": check_activity_edit_permission(identity, activity.activity_id),
    }
    if live:
        payload["current_participants"] = (
            QuestionnaireResponse.query.join(
                ActivityQuestionnaire,
                QuestionnaireResponse.questionnaire_id == ActivityQuestionnaire.questionnaire_id,
            )
            .filter(
                ActivityQuestionnaire.activity_id == activity.activity_id,
                ActivityQuestionnaire.start_time <= now,
                ActivityQuestionnaire.end_time >= now,
                QuestionnaireResponse.absent.is_(False),
                QuestionnaireResponse.status == "active",
            )
            .count()
        )
    return payload


def _validate_categories(names: list[str]) -> bool:
    return bool(names) and all(db.session.get(Category, name) is not None for name in names)


def _entry_categories_error(record: Record, names: list[str]) -> str | None:
    """条目类别必须存在且属于记录的可行类别；返回错误消息或 None。"""
    if not _validate_categories(names):
        return "类别不存在或未选择"
    invalid = [name for name in names if name not in record.categories]
    if invalid:
        return f"条目类别必须属于记录类别（{'、'.join(invalid)} 不在该记录的类别中）"
    return None


def _record_or_error(record_id: str):
    record = db.session.get(Record, record_id)
    if record is None:
        return None, _error("记录不存在")
    if not check_activity_edit_permission(g.current_identity, record.activity_id):
        return None, _error("无权限编辑此活动", 403)
    return record, None


def _has_checked_binding(activity_id, record_ids):
    # Take the SQLite writer lock before checking attendance and unlinking records.
    Activity.query.filter_by(activity_id=activity_id).update({Activity.position: Activity.position}, synchronize_session=False)
    for template in ActivityQuestionnaire.query.filter_by(activity_id=activity_id):
        locked = checked_in_seats(template)
        if any(s["record_id"] in record_ids and s["id"] in locked for s in session_config(template)["slots"]):
            return True
    return False


@admin_activities_bp.route("/api/admin/activities", methods=["GET", "POST", "PUT", "DELETE"])
@require_admin
def manage_activities():
    identity = g.current_identity

    if request.method == "GET":
        activities = [
            _activity_payload(activity, identity)
            for activity in Activity.query.order_by(Activity.position.asc()).all()
        ]
        return jsonify({"success": True, "activities": activities})

    data = request.get_json(silent=True) or {}
    if "sessions" in data:
        return _error("请在问卷设计中设置场次", 400)
    if request.method == "POST":
        name = data.get("name", "").strip()
        department = data.get("department", "")
        if not name:
            return _error("活动名称不能为空")
        if Activity.query.filter_by(name=name).first():
            return _error("活动名称已存在")

        activity_id = str(uuid.uuid4())
        position = db.session.query(func.max(Activity.position)).scalar() or 0
        activity = Activity(
            activity_id=activity_id,
            name=name,
            department=department,
            created_by=identity.get("sub"),
            position=position + 1,
        )
        activity.allowed_editors = [identity.get("sub")]
        db.session.add(activity)
        db.session.commit()
        return jsonify({"success": True, "activity_id": activity_id})

    if request.method == "PUT":
        activity_id = data.get("activity_id", "")
        activity = db.session.get(Activity, activity_id)
        if activity is None:
            return _error("活动不存在")
        is_system_admin = identity.get("role") == "system_admin"

        if "department" in data or "allowed_editors" in data:
            if not is_system_admin:
                return _error("仅系统管理员可以修改活动权限", 403)
            if "department" in data:
                activity.department = data["department"]
            if "allowed_editors" in data:
                activity.allowed_editors = data["allowed_editors"]

        db.session.commit()
        return jsonify({"success": True})

    activity_id = data.get("activity_id", "")
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        return _error("活动不存在")
    if not check_activity_edit_permission(identity, activity_id):
        return _error("无权限删除此活动", 403)
    if _has_checked_binding(activity_id, {r.record_id for r in activity.records}):
        db.session.rollback()
        return _error("活动中有已签到场次绑定的记录，不能删除该活动")
    db.session.delete(activity)
    db.session.commit()
    return jsonify({"success": True})


@admin_activities_bp.route("/api/admin/records", methods=["POST", "PUT", "DELETE"])
@require_admin
def manage_records():
    data = request.get_json(silent=True) or {}

    if request.method == "POST":
        activity_id = data.get("activity_id", "")
        record_name = data.get("record_name", "").strip()
        categories = data.get("categories", [])
        activity = db.session.get(Activity, activity_id)
        if activity is None:
            return _error("活动不存在")
        if not check_activity_edit_permission(g.current_identity, activity_id):
            return _error("无权限编辑此活动", 403)
        if not record_name:
            return _error("记录名称不能为空")
        if not _validate_categories(categories):
            return _error("请至少选择一个有效类别")
        record_id = str(uuid.uuid4())
        record = Record(record_id=record_id, record_name=record_name, position=len(activity.records))
        record.categories = categories
        activity.records.append(record)
        db.session.commit()
        return jsonify({"success": True, "record_id": record_id})

    if request.method == "PUT":
        record, error = _record_or_error(data.get("record_id", ""))
        if error:
            return error
        if "record_name" in data:
            new_name = data.get("record_name", "")
            if not new_name or not new_name.strip():
                return _error("记录名称不能为空")
            record.record_name = new_name.strip()
        if "categories" in data:
            categories = data["categories"]
            if not _validate_categories(categories):
                return _error("请至少选择一个有效类别")
            # 缩减类别时，仍在使用被移除类别的条目会失效，拒绝并要求先调整条目
            removed = set(record.categories) - set(categories)
            if removed:
                blocking = sorted(
                    {name for entry in record.entries for name in entry.categories if name in removed}
                )
                if blocking:
                    return _error(
                        f"仍有条目使用类别：{'、'.join(blocking)}，请先调整这些条目后再缩减记录类别"
                    )
            if set(record.categories) != set(categories):
                for template in ActivityQuestionnaire.query.filter_by(activity_id=record.activity_id):
                    if any(s["record_id"] == record.record_id for s in session_config(template)["slots"]):
                        template.version = (template.version or 1) + 1
            record.categories = categories
        db.session.commit()
        return jsonify({"success": True})

    record, error = _record_or_error(data.get("record_id", ""))
    if error:
        return error
    if _has_checked_binding(record.activity_id, {record.record_id}):
        db.session.rollback()
        return _error("该记录已绑定到有学生签到的场次，不能删除")
    for template in ActivityQuestionnaire.query.filter_by(activity_id=record.activity_id):
        slots = session_config(template)["slots"]
        if any(slot["record_id"] == record.record_id for slot in slots):
            if record.categories:
                template.version = (template.version or 1) + 1
            template.sessions = [{**slot, "record_id": ""} if slot["record_id"] == record.record_id else slot for slot in slots]
        if template.record_id == record.record_id:
            template.record_id = ""
    db.session.delete(record)
    db.session.commit()
    return jsonify({"success": True})


@admin_activities_bp.route("/api/admin/entries", methods=["POST", "PUT", "DELETE"])
@require_admin
def manage_entries():
    data = request.get_json(silent=True) or {}
    record, error = _record_or_error(data.get("record_id", ""))
    if error:
        return error

    if request.method == "POST":
        student_id = data.get("student_id", "").strip()
        if student_id and not student_id.isdigit():
            return _error("学号只能包含数字")
        categories = data.get("categories", list(record.categories))
        category_error = _entry_categories_error(record, categories)
        if category_error:
            return _error(category_error)
        entry = Entry(
            student_id=student_id,
            credits=float(data.get("credits", 0)),
            position=len(record.entries),
        )
        entry.categories = categories
        record.entries.append(entry)
        db.session.commit()
        return jsonify({"success": True, "entry_id": entry.entry_id})

    if request.method == "PUT":
        entry = None
        if data.get("entry_id") is not None:
            entry = db.session.get(Entry, int(data["entry_id"]))
            if entry is None or entry.record_id != record.record_id:
                entry = None
        else:
            student_id = data.get("student_id")
            entry = next((item for item in record.entries if item.student_id == student_id), None)
        if entry is None:
            return _error("条目不存在")
        if "credits" in data:
            entry.credits = float(data["credits"])
        if "categories" in data:
            category_error = _entry_categories_error(record, data["categories"])
            if category_error:
                return _error(category_error)
            entry.categories = data["categories"]
        db.session.commit()
        return jsonify({"success": True})

    if data.get("entry_id") is not None:
        entry = db.session.get(Entry, int(data["entry_id"]))
        if entry is None or entry.record_id != record.record_id:
            return _error("条目不存在")
        db.session.delete(entry)
        deleted = 1
    else:
        student_id = data.get("student_id")
        matches = [entry for entry in record.entries if entry.student_id == student_id]
        deleted = len(matches)
        for entry in matches:
            db.session.delete(entry)
    db.session.commit()
    return jsonify({"success": True, "deleted": deleted})


@admin_activities_bp.get("/api/admin/activities/<activity_id>/records")
@require_admin
def get_activity_records(activity_id: str):
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        return _error("活动不存在")
    records = [
        {
            "record_id": record.record_id,
            "record_name": record.record_name,
            "entries_count": len(record.entries),
            "categories": record.categories,
        }
        for record in activity.records
    ]
    return jsonify({"success": True, "records": records})


@admin_activities_bp.get("/api/admin/records/<record_id>")
@require_admin
def get_record_detail(record_id: str):
    record = db.session.get(Record, record_id)
    if record is None:
        return _error("记录不存在")
    activity = record.activity
    entries = []
    for entry in record.entries:
        student = db.session.get(Student, entry.student_id)
        entries.append(
            {
                "entry_id": entry.entry_id,
                "student_id": entry.student_id,
                "student_name": student.name if student else "(学生不存在)",
                "credits": _number(entry.credits),
                "categories": entry.categories,
                "student_exists": student is not None,
            }
        )
    return jsonify(
        {
            "success": True,
            "record": {
                "record_id": record.record_id,
                "record_name": record.record_name,
                "activity_id": record.activity_id,
                "activity_name": activity.name if activity else "未知",
                "categories": record.categories,
                "activity_categories": activity.categories if activity else [],
                "entries": entries,
            },
        }
    )


@admin_activities_bp.get("/api/admin/records/<record_id>/checked_in_missing")
@require_admin
def checked_in_missing(record_id: str):
    """该记录下"已签到（有效）但还没有条目"的学生，供录入学分时对照/快速添加。

    签到有效性规则与问卷一致：名额内签到即有效；候补签到须管理员确认或转正。
    """
    record = db.session.get(Record, record_id)
    if record is None:
        return _error("记录不存在")
    if not check_activity_edit_permission(g.current_identity, record.activity_id):
        return _error("无权限", 403)
    return jsonify(success=True, students=_checked_in_missing(record))


def _checked_in_missing(record, *, writing=False):
    record_id = record.record_id
    templates = (
        ActivityQuestionnaire.query.filter_by(activity_id=record.activity_id)
        .order_by(ActivityQuestionnaire.created_time.desc())
        .all()
    )
    students = []
    entered = {entry.student_id for entry in record.entries}
    for template in templates:
        if writing:
            prepare_write(template)
        ranks = active_rank_map(template.questionnaire_id)
        bindings = {s["id"]:s["record_id"] for s in (session_config(template) or {}).get("slots", [])}
        responses = (
            QuestionnaireResponse.query.filter_by(
                questionnaire_id=template.questionnaire_id, status="active"
            )
            .order_by(QuestionnaireResponse.checked_in_at.asc())
            .all()
        )
        for response in responses:
            if (
                not response.checked_in_at
                or bindings.get(response.assigned_session) != record_id
                or response.absent
                or response.student_id in entered
            ):
                continue
            payload = response_payload(response, template, ranks=ranks)
            if payload["checkin_state"] != "valid":
                continue
            entered.add(response.student_id)
            students.append(
                {
                    "student_id": response.student_id,
                    "student_name": response.student_name,
                    "categories": list(record.categories),
                    "checked_in_at": payload["checked_in_at"],
                }
            )
    return students


@admin_activities_bp.route("/api/admin/records/<record_id>/batch/<mode>/template", methods=["GET", "POST"])
@require_admin
def entry_template(record_id, mode):
    record, error = _record_or_error(record_id)
    if error:
        return error
    if mode not in ENTRY_HEADERS:
        return _error("未知的模板类型", 404)
    rows = []
    if mode == "update":
        selected = (request.get_json(silent=True) or {}).get("student_ids", [])
        if not isinstance(selected, list) or not selected or not all(isinstance(v, str) for v in selected):
            return _error("请先选择需要修改的条目", 400)
        wanted = set(selected)
        for entry in record.entries:
            if entry.student_id in wanted:
                student = db.session.get(Student, entry.student_id)
                rows.append([entry.entry_id, entry.student_id, student.name if student else "",
                             entry.credits, "、".join(entry.categories), None, None])
        if not rows:
            return _error("选中条目已不存在", 400)
    elif mode == "checkin":
        rows = [[s["student_id"], s["student_name"], None, None] for s in _checked_in_missing(record)]
    title = {"add":"学分录入","checkin":"已签到补录","update":"学分修改"}[mode]
    return template_file(record.record_name + "_" + title + "模板", ENTRY_HEADERS[mode], rows)


def _resolve_credit_names(rows, selections):
    """Resolve each name under the import's writer lock, before changing any entries."""
    if not isinstance(selections, dict) or not all(isinstance(v, str) for v in selections.values()):
        raise ValueError("重名确认格式不正确")
    remaining = dict(selections)
    candidates_by_name = {}
    resolved = {}
    ambiguous = []
    for line, row in rows:
        name = row.get("学号或姓名", "")
        if not name or name.isdigit():
            continue
        if name not in candidates_by_name:
            candidates_by_name[name] = [s.student_id for s in Student.query.filter_by(name=name).order_by(Student.student_id)]
        ids = candidates_by_name[name]
        selected = remaining.pop(str(line), None)
        if selected is not None:
            if selected not in ids:
                raise ValueError(f"第 {line} 行：所选学号与姓名不匹配，请重新上传并确认")
            resolved[line] = selected
        elif len(ids) > 1:
            ambiguous.append({"line": line, "name": name, "student_ids": ids, "credits": row.get("学分", "")})
        elif ids:
            resolved[line] = ids[0]
    if remaining:
        raise ValueError("重名确认与表格行不符，请重新上传")
    return resolved, ambiguous


@admin_activities_bp.post("/api/admin/records/<record_id>/batch/<mode>")
@require_admin
def import_entry_xlsx(record_id, mode):
    record, error = _record_or_error(record_id)
    if error:
        return error
    if mode not in ENTRY_HEADERS:
        return _error("未知的录入类型", 404)
    try:
        rows = read_rows(ENTRY_HEADERS[mode])
        selected = set()
        if mode == "update":
            selection = json.loads(request.form.get("student_ids", "[]"))
            if not isinstance(selection, list) or not selection or not all(isinstance(s, str) for s in selection):
                raise ValueError("请先选择要修改的学生")
            selected = set(selection)
        # Serialize the recheck of the roster/current entries with the writes.
        Record.query.filter_by(record_id=record_id).update({Record.position: Record.position}, synchronize_session=False)
        db.session.refresh(record)
        if not check_activity_edit_permission(g.current_identity, record.activity_id):
            db.session.rollback()
            return _error("无权限", 403)
        resolved = {}
        if mode == "add":
            resolved, ambiguous = _resolve_credit_names(rows, json.loads(request.form.get("name_selections", "{}")))
            if ambiguous:
                db.session.rollback()
                return jsonify(success=False, ambiguous_names=ambiguous, message="请确认重名学生的学号")
        entries_by_student = defaultdict(list)
        for entry in record.entries:
            entries_by_student[entry.student_id].append(entry)
        missing = {s["student_id"]:s for s in _checked_in_missing(record, writing=True)} if mode == "checkin" else {}
        seen = set()
        added = updated = ignored = 0
        for line, row in rows:
            def invalid(reason):
                raise ValueError(f"第 {line} 行：{reason}")

            if mode == "update":
                if "新学分" not in row and "新类别" not in row:
                    continue
                entry = db.session.get(Entry, int(row["条目ID"])) if row.get("条目ID", "").isdigit() else None
                if not entry or entry.record_id != record_id or entry.student_id != row.get("学号"):
                    invalid("条目标识与记录不符")
                if entry.student_id not in selected:
                    invalid("该学生不在本次选中范围内")
                if str(entry.entry_id) in seen:
                    invalid("条目重复")
                seen.add(str(entry.entry_id))
                try:
                    original_credits = float(row.get("原学分", ""))
                except ValueError:
                    invalid("原学分不正确，请重新下载模板")
                if entry.credits != original_credits or "、".join(entry.categories) != row.get("原类别", ""):
                    invalid("原条目已改变，请重新下载模板")
                targets = [entry]
                credit_text = row.get("新学分")
                category_text = row.get("新类别")
            else:
                if mode == "checkin" and "学分" not in row and "类别" not in row:
                    continue
                identifier = row.get("学号或姓名" if mode == "add" else "学号", "")
                if not identifier:
                    invalid("请填写学号")
                if mode == "checkin" and (identifier not in missing or missing[identifier]["student_name"] != row.get("姓名")):
                    invalid("学生已录入或不在当前记录的已签到名单中，请重新下载")
                if identifier.isdigit() and (not identifier.isascii() or len(identifier) > 32):
                    invalid("请填写不超过 32 位的半角数字学号")
                sid = identifier if mode == "checkin" or identifier.isdigit() else resolved.get(line)
                if not sid:
                    ignored += 1
                    continue
                if sid in seen:
                    invalid("同一学生在本批次出现多次")
                seen.add(sid)
                matches = entries_by_student[sid]
                if len(matches) > 1:
                    invalid("该学生有多个条目，请用批量修改模板指定条目")
                if matches:
                    targets = [matches[0]]
                else:
                    entry = Entry(student_id=sid, credits=0, position=len(record.entries))
                    record.entries.append(entry)
                    targets = [entry]
                    added += 1
                credit_text = row.get("学分")
                if credit_text is None:
                    invalid("请填写学分")
                category_text = row.get("类别", "")
            credits = None
            if credit_text is not None:
                try:
                    credits = float(credit_text)
                except ValueError:
                    invalid("学分格式不正确")
                if not math.isfinite(credits):
                    invalid("学分必须是有限数字")
            categories = None
            if category_text is not None:
                categories = list_value(category_text, record.categories) if category_text else list(record.categories)
                reason = _entry_categories_error(record, categories)
                if reason or len(set(categories)) != len(categories):
                    invalid(reason or "类别重复")
            for entry in targets:
                if credits is not None:
                    entry.credits = credits
                if categories is not None:
                    entry.categories = categories
                updated += 1
        if not updated and not ignored:
            raise ValueError("请至少填写一行需要录入或修改的数据")
        db.session.commit()
        return jsonify(success=True, added=added, updated=updated-added, ignored=ignored, errors=[],
                       message=f"新增 {added}，更新 {updated-added}，未匹配 {ignored}")
    except ValueError as exc:
        db.session.rollback()
        return _error(str(exc) + "；本批次未保存", 400)


@admin_activities_bp.post("/api/admin/entries/batch_delete")
@require_admin
def batch_delete_entries():
    data = request.get_json(silent=True) or {}
    record, error = _record_or_error(data.get("record_id", ""))
    if error:
        return error
    student_ids = set(data.get("student_ids", []))
    matches = [entry for entry in record.entries if entry.student_id in student_ids]
    for entry in matches:
        db.session.delete(entry)
    db.session.commit()
    return jsonify({"success": True, "deleted": len(matches)})
