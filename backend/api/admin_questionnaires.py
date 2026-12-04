"""Questionnaire administration API."""

from __future__ import annotations

import uuid

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from backend.auth.decorators import require_admin, require_system_admin
from backend.extensions import db
from backend.models import (
    Activity,
    ActivityQuestionnaire,
    QuestionnaireResponse,
    Student,
    Record,
)
from backend.services import checkin as attendance
from backend.services.batch_xlsx import read_rows, template_file
from backend.services.registration_xlsx import (
    answer_cell, configure_registration_sheet, export_answer, question_header, registration_columns, registration_row, session_values,
)
from backend.services.exporters import xlsx_file_response
from backend.services.permissions import check_activity_edit_permission
from backend.services.questionnaires import (
    bound_record,
    clear_checkin_codes,
    normalize_body,
    normalize_custom_questions,
    questionnaire_has_category_question,
    record_categories,
    template_body,
    validate_template_window,
    registration_state,
    category_order,
    answer_definition,
    template_snapshot,
    validate_answers,
    questionnaire_now,
    next_window_change,
)
from backend.services.session_allocation import changed, checked_in_seats, occupied_seats, checkin_enabled, prepare_write, ranked_sessions, default_config, validate_config, session_counts, session_config
from backend.services.ranking import active_rank_map, format_datetime, response_payload
from backend.services.students import PHONE_PATTERN, registration_profile_complete
from backend.services.xlsx_times import parse_xlsx_time, question_mode


admin_questionnaires_bp = Blueprint("admin_questionnaires", __name__)


def _error(message: str, status: int = 200, **extra):
    return jsonify({"success": False, "message": message, **extra}), status


def _forbidden(template: ActivityQuestionnaire) -> bool:
    """问卷权限：绑定活动的问卷权限同活动（编辑者即可管理）；独立问卷仅限系统管理员。"""
    identity = g.current_identity
    if identity.get("role") == "system_admin":
        return False
    if template.is_standalone:
        return True
    return not check_activity_edit_permission(identity, template.activity_id)


def _activity_name(activity_id: str) -> str:
    if not activity_id:
        return "独立问卷"
    activity = db.session.get(Activity, activity_id)
    return activity.name if activity else "未知活动"


def _template_payload(item: ActivityQuestionnaire, now=None) -> dict:
    response_count = QuestionnaireResponse.query.filter_by(
        questionnaire_id=item.questionnaire_id,
        status="active", absent=False,
    ).count()
    state = registration_state(item, now)
    record = bound_record(item)
    categories = record_categories(item)
    return {
        "questionnaire_id": item.questionnaire_id,
        "questionnaire_type": "standalone" if item.is_standalone else "activity_template",
        "title": item.title,
        "activity_name": _activity_name(item.activity_id),
        "activity_id": item.activity_id,
        "record_id": record.record_id if record else "",
        "record_name": record.record_name if record else "",
        "record_categories": categories,
        "start_time": format_datetime(item.start_time),
        "end_time": format_datetime(item.end_time),
        "max_participants": item.max_participants,
        "response_count": response_count,
        "status": "active" if state == "open" else "closed",
        "created_time": format_datetime(item.created_time),
        "is_ended": state in {"ended", "closed"},
        "registration_state": state,
        "allocation_due": format_datetime(item.allocation_due),
        "sessions": session_counts(item),
        "checked_in_slot_ids": list(checked_in_seats(item)),
        "has_category_question": len(categories) >= 2,
        "custom_questions": item.custom_questions or [],
        "body": template_body(item),
        "version": item.version,
        # 各场次的签到与公开码开关见 sessions。
        "checkin_open": bool(getattr(item, "checkin_open", False)),
    }


def _resolve_record(activity_id: str, record_id: str) -> tuple[Record | None, str | None]:
    """校验问卷绑定的记录：选了活动必须选记录，且记录须属于该活动。"""
    if not activity_id:
        return None, None  # 独立问卷不绑定记录
    if not record_id:
        return None, None
    record = db.session.get(Record, record_id)
    if record is None or record.activity_id != activity_id:
        return None, "记录不存在或不属于该活动"
    return record, None


def _sync_activity_questionnaire_fields(activity_id: str) -> None:
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        return
    template = (
        ActivityQuestionnaire.query.filter_by(activity_id=activity_id)
        .order_by(ActivityQuestionnaire.created_time.desc())
        .first()
    )
    if template is None:
        activity.has_questionnaire = False
        activity.questionnaire_start = None
        activity.questionnaire_end = None
        activity.max_participants = 0
    else:
        activity.has_questionnaire = True
        activity.questionnaire_start = template.start_time
        activity.questionnaire_end = template.end_time
        activity.max_participants = template.max_participants


@admin_questionnaires_bp.get("/api/admin/questionnaires/all")
@require_admin
def all_questionnaires():
    """列出问卷模板：系统管理员看全部；普通管理员只看其可编辑活动绑定的问卷。"""
    identity = g.current_identity
    items = ActivityQuestionnaire.query.all()
    if identity.get("role") != "system_admin":
        items = [
            item
            for item in items
            if not item.is_standalone and check_activity_edit_permission(identity, item.activity_id)
        ]
    now = questionnaire_now()
    questionnaires = sorted(
        (_template_payload(item, now) for item in items),
        key=lambda item: item.get("created_time", ""),
        reverse=True,
    )
    return jsonify({"success": True, "questionnaires": questionnaires, "total": len(questionnaires), "refresh_in_ms": next_window_change(items, now)})


@admin_questionnaires_bp.put("/api/admin/questionnaire/update")
@require_admin
def update_questionnaire():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("请提供问卷编号和报名时间", 400)
    template = db.session.get(ActivityQuestionnaire, data.get("questionnaire_id", ""))
    if template is None:
        return _error("问卷不存在", 404)
    if _forbidden(template):
        return _error("无权限操作该问卷", 403)
    if not ({"start_time", "end_time"} & data.keys()):
        return _error("开放状态由报名时间决定，请修改开始或截止时间", 400)
    now = prepare_write(template)
    if _forbidden(template):
        return _error("无权限操作该问卷", 403)
    return _save_dates(template, data, now)


def _save_dates(template, data, now):
    start, end, error = validate_template_window(data.get("start_time", template.start_time),
                                                data.get("end_time", template.end_time))
    if error:
        return _error(error)
    template.start_time, template.end_time = start, end
    changed(template, now)
    if template.activity_id:
        _sync_activity_questionnaire_fields(template.activity_id)
    db.session.commit()
    return jsonify(success=True, message="报名时间已保存", version=template.version)


def _remove_template(template):
    prepare_write(template)
    activity_id = template.activity_id
    db.session.delete(template)
    db.session.flush()
    if activity_id:
        _sync_activity_questionnaire_fields(activity_id)
    db.session.commit()


@admin_questionnaires_bp.delete("/api/admin/questionnaire/<questionnaire_id>")
@require_admin
def delete_questionnaire(questionnaire_id: str):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template:
        if _forbidden(template):
            return _error("无权限操作该问卷", 403)
        _remove_template(template)
        return jsonify({"success": True, "message": "删除成功"})
    return _error("问卷不存在")


@admin_questionnaires_bp.post("/api/admin/questionnaire/create_template")
@require_admin
def create_template():
    data = request.get_json(silent=True) or {}
    activity_id = data.get("activity_id", "").strip()
    title = data.get("title", "").strip()
    standalone = not activity_id
    if standalone:
        # 未绑定活动的问卷仅系统管理员可创建
        if g.current_identity.get("role") != "system_admin":
            return _error("独立问卷仅系统管理员可以创建", 403)
    elif db.session.get(Activity, activity_id) is None:
        return _error("活动不存在")
    elif not check_activity_edit_permission(g.current_identity, activity_id):
        return _error("无权限为该活动创建问卷", 403)
    if not title:
        return _error("请输入问卷标题")
    try:
        max_participants = int(data.get("max_participants", 0))
        if max_participants < 0:
            return _error("最大人数不能为负数")
    except (TypeError, ValueError):
        return _error("最大人数必须是数字")
    start, end, error = validate_template_window(
        data.get("start_time"), data.get("end_time"),
    )
    if error:
        return _error(error)
    if not standalone:
        Activity.query.filter_by(activity_id=activity_id).update({Activity.position: Activity.position}, synchronize_session=False)
        overlap = ActivityQuestionnaire.query.filter_by(activity_id=activity_id).filter(
            ActivityQuestionnaire.start_time <= end, ActivityQuestionnaire.end_time >= start
        ).first()
        if overlap:
            return _error("该活动在此时间段已存在问卷")
    record, error = _resolve_record(activity_id, data.get("record_id", "").strip())
    if error:
        return _error(error)
    questions, error = normalize_custom_questions(data.get("custom_questions", []))
    if error:
        return _error(error)
    body, error = normalize_body(data.get("body"), questions)
    if error:
        return _error(error)

    config = default_config()
    config["slots"] = data.get("sessions", config["slots"])
    error = validate_config(config, activity_id)
    if error:
        return _error(error)
    if len(config["slots"]) == 1 and record and not config["slots"][0]["record_id"]:
        config["slots"][0]["record_id"] = record.record_id
    primary_record_id = config["slots"][0]["record_id"] if len(config["slots"]) == 1 else (record.record_id if record else "")
    template = ActivityQuestionnaire(
        sessions=config["slots"],
        questionnaire_id=str(uuid.uuid4()),
        activity_id=activity_id,
        record_id=primary_record_id,
        title=title,
        start_time=start,
        end_time=end,
        max_participants=max_participants,
        custom_questions=questions,
        body=body,
        created_time=questionnaire_now(),
        status="active",
    )
    template.has_category_question = questionnaire_has_category_question(template)
    db.session.add(template)
    try:
        db.session.flush()
        if not standalone:
            _sync_activity_questionnaire_fields(activity_id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return _error("该活动已存在问卷")
    return jsonify({"success": True, "message": "创建成功", "questionnaire_id": template.questionnaire_id})


@admin_questionnaires_bp.put("/api/admin/questionnaire/template/<questionnaire_id>")
@require_admin
def update_template(questionnaire_id: str):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    if _forbidden(template):
        return _error("无权限操作该问卷", 403)
    now = prepare_write(template)
    if _forbidden(template):
        return _error("无权限操作该问卷", 403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("问卷数据格式不正确", 400)
    if data and data.keys() <= {"start_time", "end_time"}:
        return _save_dates(template, data, now)
    start, end = template.start_time, template.end_time
    if "start_time" in data or "end_time" in data:
        start, end, error = validate_template_window(
            data.get("start_time", start), data.get("end_time", end)
        )
        if error:
            return _error(error)
    title = data.get("title", template.title).strip()
    if not title:
        return _error("请输入问卷标题")
    try:
        max_participants = int(data.get("max_participants", template.max_participants))
        if max_participants < 0:
            return _error("最大人数不能为负数")
    except (TypeError, ValueError):
        return _error("最大人数必须是数字")
    questions, error = normalize_custom_questions(data.get("custom_questions", template.custom_questions or []), preserve_ids=True)
    if error:
        return _error(error)
    body, error = normalize_body(data.get("body", template.body if "custom_questions" not in data else None), questions)
    if error:
        return _error(error)
    system = g.current_identity.get("role") == "system_admin"
    old_activity = template.activity_id
    activity_id = data.get("activity_id", old_activity)
    if activity_id != old_activity:
        if not system:
            return _error("无权限更改所属活动", 403)
        if activity_id and db.session.get(Activity, activity_id) is None:
            return _error("活动不存在")
    record_id = data.get("record_id", template.record_id if activity_id == old_activity else "").strip()
    record, error = _resolve_record(activity_id, record_id)
    if error:
        return _error(error)

    stays_frozen = now > end
    checked = checked_in_seats(template)
    old_slots = session_config(template)["slots"]
    existing_slots = old_slots if activity_id == old_activity else [{**s, "record_id": ""} for s in old_slots]
    config = {"slots": data.get("sessions", existing_slots)}
    if "sessions" not in data and "record_id" in data and len(old_slots) == 1:
        config["slots"] = [{**old_slots[0], "record_id": record_id}]
    error = validate_config(config, activity_id, locked_slots=checked)
    if error:
        return _error(error)
    if len(config["slots"]) == 1:
        slot = config["slots"][0]
        if not slot["record_id"] and "record_id" in data and record:
            slot["record_id"] = record.record_id
        record_id = slot["record_id"]
    protected = occupied_seats(template) if stays_frozen else checked
    if not system and max_participants and max_participants != template.max_participants and max_participants < sum(protected.values()):
        return _error("总人数上限不能小于已锁定的报名人数")
    slots_changed = old_slots != config["slots"]
    updated_slots = {s["id"]:s for s in config["slots"]}
    if slots_changed and not system:
        for old in old_slots:
            if old["id"] in checked and updated_slots.get(old["id"]) != old:
                return _error(f"场次「{old['name'] or '未命名场次'}」已有学生签到，不能修改或删除该场次")
        if any(slot not in updated_slots or (updated_slots[slot]["capacity"] and n > updated_slots[slot]["capacity"])
               for slot, n in protected.items()):
            return _error("场次名额不能小于已锁定的报名人数")
        for row in QuestionnaireResponse.query.filter_by(questionnaire_id=questionnaire_id, status="active"):
            if any(v not in updated_slots for v in row.session_choices or []):
                return _error("已有报名选择该场次，请保留该场次")
    if slots_changed:
        template.open_sessions = [s for s in template.open_sessions or [] if s in updated_slots]
        template.checkin_open = bool(template.open_sessions)
        template.checkin_rounds = {k:v for k,v in (template.checkin_rounds or {}).items() if k in template.open_sessions}
    template.sessions = config["slots"]

    content_changed = answer_definition(template.custom_questions or [], old_slots) != answer_definition(questions, config["slots"])
    template.activity_id = activity_id
    template.title = title
    template.start_time = start
    template.end_time = end
    template.max_participants = max_participants
    template.record_id = record_id if activity_id else ""
    template.has_category_question = questionnaire_has_category_question(template)
    template.custom_questions = questions
    template.body = body
    changed(template, now)
    if content_changed:
        template.version = (template.version or 1) + 1
    if old_activity and old_activity != activity_id:
        _sync_activity_questionnaire_fields(old_activity)
    if activity_id:
        _sync_activity_questionnaire_fields(activity_id)
    db.session.commit()
    return jsonify({"success": True, "message": "更新成功", "version": template.version})


@admin_questionnaires_bp.delete("/api/admin/questionnaire/template/<questionnaire_id>")
@require_admin
def delete_template(questionnaire_id: str):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    if _forbidden(template):
        return _error("无权限操作该问卷", 403)
    _remove_template(template)
    return jsonify({"success": True, "message": "删除成功"})


@admin_questionnaires_bp.get("/api/admin/questionnaire/responses/<questionnaire_id>")
@require_admin
def questionnaire_responses(questionnaire_id: str):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    if _forbidden(template):
        return _error("无权限查看该问卷", 403)
    responses = []
    ranks = active_rank_map(questionnaire_id)
    for response in QuestionnaireResponse.query.filter_by(questionnaire_id=questionnaire_id).all():
        payload = response_payload(response, template, ranks=ranks)
        # Staff roster contains eligibility and receipts, never student tickets.
        payload["slot_checkin_open"] = checkin_enabled(template, response)
        responses.append(payload)
    responses.sort(key=lambda item: (item["status"] != "active", item["submit_time"]))
    return jsonify({"success": True, "responses": responses})


@admin_questionnaires_bp.get("/api/admin/questionnaire/responses/<questionnaire_id>/export")
@require_admin
def export_responses(questionnaire_id: str):
    """导出填写记录为 xlsx：基本信息 + 状态 + 每道题目的答案各一列。

    答案列以提交时保存的问卷快照为准（模板修改后历史提交仍能对应到原题目），
    列集合取当前模板与所有快照题目的并集（按题目 ID 去重、保持顺序）。
    """
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    if _forbidden(template):
        return _error("无权限导出该问卷", 403)

    responses = QuestionnaireResponse.query.filter_by(questionnaire_id=questionnaire_id).all()
    question_columns: list[tuple[str, str]] = []  # (question_id, question_text)
    definitions = {}

    def _collect(questions: list[dict]) -> None:
        for question in questions:
            if question.get("question_type") == "description":
                continue
            qid = question.get("question_id")
            if qid and qid not in definitions:
                definitions[qid] = question
                question_columns.append((qid, question_header(question)))

    _collect(template.custom_questions or [])
    for response in responses:
        snapshot = response.template_snapshot or {}
        _collect(snapshot.get("custom_questions", []))

    slot_values = session_values(session_config(template)["slots"])
    rows = []
    ranks = active_rank_map(questionnaire_id)
    for response in responses:
        payload = response_payload(response, template, ranks=ranks)
        original = {q["question_id"]: q for q in (response.template_snapshot or {}).get("custom_questions", [])}
        if response.status == "cancelled":
            status_text = "已取消"
        elif payload["absent"]:
            status_text = "缺席"
        elif payload["allocation_failed"]:
            status_text = "失败"
        elif payload["needs_session_choices"]:
            status_text = "待补场次"
        elif payload["allocation_pending"]:
            status_text = "待统一分配"
        elif payload["is_ended"]:
            status_text = "成功" if payload["is_selected"] else "候补" if payload["is_waitlist"] else "未入选"
        else:
            status_text = "候补" if payload["is_waitlist"] else "成功"
        checkin_text = {
            "absent": "缺席",
            "valid": "已签到",
            "pending": "待确认（候补）",
        }.get(payload["checkin_state"], "未签到")
        rows.append(
            (
                payload["rank"] if payload["rank"] > 0 else "-",
                response.student_id,
                response.student_name,
                response.phone,
                response.wechat,
                answer_cell(payload["category_preferences"]),
                response.submit_time.replace(microsecond=0),
                status_text,
                response.template_version or "",
                checkin_text,
                response.checked_in_at,
                payload["assigned_session"] or ("未命名场次" if payload["is_selected"] and session_config(template) else ""),
                answer_cell([slot_values.get(sid, sid) for sid in response.session_choices or []]),
                payload["assigned_session_id"], payload["assigned_session_time"], payload["assigned_record_id"],
                attendance.METHOD_NAMES.get(payload["checkin_method"], "历史签到" if response.checked_in_at else ""),
                payload["checkin_operator"],
                *(export_answer((response.custom_answers or {}).get(qid, {}).get("answer"),
                                original.get(qid, definitions[qid])) for qid, _ in question_columns),
            )
        )
    rows.sort(key=lambda row: (row[7] == "已取消", row[6]))
    safe_title = (
        template.title.replace(",", "_").replace("\n", "_").replace("\r", "_").replace("/", "_")
    )
    return xlsx_file_response(
        f"{safe_title}_填写记录.xlsx",
        safe_title[:31] or "填写记录",
        ["排名", "学号", "姓名", "手机号", "微信号", "意向学分类别", "报名时间", "状态", "问卷版本", "签到", "签到时间", "分配场次", "场次志愿", "场次 ID", "场次时间", "绑定记录 ID", "签到方式", "签到操作人"]
        + [text for _, text in question_columns],
        rows,
    )


@admin_questionnaires_bp.get("/api/admin/questionnaire/<questionnaire_id>/registrations/batch/template")
@require_admin
def registration_template(questionnaire_id):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None or _forbidden(template):
        return _error("无权限操作该问卷", 403)
    columns = registration_columns(template, show_slot_categories=True)
    return template_file("报名补录模板", [label for label, _, _ in columns],
                         configure_sheet=lambda sheet: configure_registration_sheet(sheet, columns))


@admin_questionnaires_bp.post("/api/admin/questionnaire/<questionnaire_id>/registrations/batch")
@require_admin
def batch_registrations(questionnaire_id):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None or _forbidden(template):
        return _error("无权限操作该问卷", 403)
    columns = registration_columns(template)
    header = [label for label, _, _ in columns]
    try:
        time_columns = {label: question_mode(field) for label, kind, field in columns if kind == "question" and question_mode(field)}
        raw_rows = read_rows(header, limit=1000, time_columns={"报名时间": "timestamp", **time_columns})
        now = prepare_write(template)
        if _forbidden(template):
            db.session.rollback()
            return _error("无权限操作该问卷", 403)
        columns = registration_columns(template)
        if header != [label for label, _, _ in columns]:
            raise ValueError("问卷表头已改变，请重新下载模板")
        rows = [(line, registration_row(line, values, columns)) for line, values in raw_rows]
    except ValueError as exc:
        db.session.rollback()
        return _error(str(exc), 400)
    ended = registration_state(template, now) in {"ended", "closed"}
    questions = {q["question_id"]: q for q in template.custom_questions or []}
    snapshot = template_snapshot(template)
    seen = set()
    for index, data in rows:
        def invalid(message):
            db.session.rollback()
            return _error(f"第 {index} 行：{message}；本批次未保存")

        if not isinstance(data, dict):
            return invalid("数据格式错误")
        sid = data.get("student_id")
        if not isinstance(sid, str) or not sid.strip() or sid.strip() in seen:
            return invalid("学号为空或重复")
        sid = sid.strip()
        seen.add(sid)
        student = db.session.get(Student, sid)
        if not student or not registration_profile_complete(student):
            return invalid("学生不存在或注册问卷缺少联系方式")
        response = QuestionnaireResponse.query.filter_by(questionnaire_id=questionnaire_id, student_id=sid).first()
        if response and response.status == "active":
            return invalid("学生已经报名")
        submitted = now
        if data.get("submit_time") and not ended:
            try:
                submitted = parse_xlsx_time(data["submit_time"], "timestamp")
                if submitted > now:
                    return invalid("报名时间不能晚于当前北京时间")
            except (ValueError, OverflowError):
                return invalid("报名时间无效，请填 ISO 时间（如 2026-12-01T09:30:00）或 Excel 日期时间")
        answers = data.get("custom_answers", {})
        if not isinstance(answers, dict) or any(key not in questions for key in answers):
            return invalid("答案未对应到当前问卷")
        error = validate_answers([questions[key] for key in answers], answers)
        if error:
            return invalid(error)
        choices, error = ranked_sessions(template, data, allow_missing=True)
        if error:
            return invalid(error)
        category, prefs, error = category_order(template, data, choices, allow_missing=True)
        if error:
            return invalid(error)
        if response is None:
            response = QuestionnaireResponse(response_id=str(uuid.uuid4()), questionnaire_id=questionnaire_id, student_id=sid)
            db.session.add(response)
        response.student_name, response.phone, response.wechat = student.name, student.phone, student.wechat
        response.submit_time, response.status = submitted, "active"
        response.session_choices = choices
        response.custom_answers, response.intended_category, response.category_preferences = answers, category, prefs
        response.template_snapshot, response.template_version = snapshot, template.version
        response.absent, response.checked_in_at, response.checkin_confirmed = False, None, False
        response.checkin_method = response.checkin_operator = ""
        response.assigned_session, response.checkin_code = "", ""
    db.session.flush()
    changed(template, now)
    db.session.commit()
    return jsonify(success=True, message=f"已补录 {len(rows)} 人")


@admin_questionnaires_bp.put("/api/admin/questionnaire/response/<response_id>")
@require_admin
def update_response(response_id: str):
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return _error("记录不存在")
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None or _forbidden(template):
        return _error("无权限操作该问卷", 403)
    data = request.get_json(silent=True) or {}
    phone = data.get("phone", "").strip()
    if phone:
        if not PHONE_PATTERN.fullmatch(phone):
            return _error("手机号格式不正确")
        response.phone = phone
    if data.get("wechat"):
        response.wechat = data["wechat"].strip()
    if "category_preferences" in data or "intended_category" in data or "session_choices" in data:
        choices, error = ranked_sessions(template, {"session_choices": data.get("session_choices", response.session_choices or [])}, allow_missing=True)
        if error:
            return _error(error)
        options = record_categories(template, choices)
        values = data
        if "session_choices" in data and "category_preferences" not in data and "intended_category" not in data:
            saved = [v for v in response.category_preferences or [] if v in options]
            values = {"category_preferences": saved + [v for v in options if v not in saved]}

        value, preferences, error = category_order(template, values, choices)
        if error:
            return _error(error)
        response.intended_category, response.category_preferences = value, preferences
    if "session_choices" in data:
        now = prepare_write(template)
        if not session_config(template) or (now > template.end_time and response.assigned_session) or response.checked_in_at:
            return _error("无法修改已锁定的场次")
        choices, error = ranked_sessions(template, data)
        if error:
            return _error(error)
        response.session_choices = choices
        changed(template, now)
    db.session.commit()
    return jsonify({"success": True, "message": "修改成功"})


@admin_questionnaires_bp.delete("/api/admin/questionnaire/response/<response_id>")
@require_admin
def delete_response(response_id: str):
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return _error("记录不存在")
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None or _forbidden(template):
        return _error("无权限操作该问卷", 403)
    now = prepare_write(template)
    db.session.delete(response)
    changed(template, now)
    db.session.commit()
    return jsonify({"success": True, "message": "删除成功"})


# ========== 现场签到 ==========


def _prepare_checkin(template):
    """Serialize admission/attendance changes, then verify current edit rights."""
    prepare_write(template)
    if _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    return None


def _requested_slot(template):
    slots = session_config(template)["slots"]
    data = request.get_json(silent=True) or {}
    return data.get("session") or (slots[0]["id"] if len(slots) == 1 else None)


@admin_questionnaires_bp.post("/api/admin/questionnaire/<questionnaire_id>/checkin/open")
@require_admin
def open_checkin(questionnaire_id: str):
    """Open a slot once; repeated open requests keep its current round."""
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return attendance.reject("问卷不存在")
    if _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    error = _prepare_checkin(template)
    if error:
        return error
    slot = _requested_slot(template)
    if not isinstance(slot, str) or slot not in [s["id"] for s in session_config(template)["slots"]]:
        return attendance.reject("请选择要开启签到的场次")
    if not attendance.round_for(template, slot):
        template.checkin_rounds = {**(template.checkin_rounds or {}), slot: attendance.new_round()}
    template.open_sessions = list(dict.fromkeys([*(template.open_sessions or []), slot]))
    template.checkin_open = True
    template.checkin_code = ""
    db.session.commit()
    return jsonify(success=True, message="该场次签到已开启")


@admin_questionnaires_bp.post("/api/admin/questionnaire/<questionnaire_id>/checkin/close")
@require_admin
def close_checkin(questionnaire_id: str):
    """关闭所选场次并结束本轮公开码和个人码。"""
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return attendance.reject("问卷不存在")
    if _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    error = _prepare_checkin(template)
    if error:
        return error
    slot = _requested_slot(template)
    if not isinstance(slot, str) or slot not in [s["id"] for s in session_config(template)["slots"]]:
        return attendance.reject("请选择要关闭签到的场次")
    template.open_sessions = [key for key in template.open_sessions or [] if key != slot]
    template.checkin_rounds = {k:v for k,v in (template.checkin_rounds or {}).items() if k != slot}
    clear_checkin_codes(questionnaire_id, slot)
    template.checkin_open = bool(template.open_sessions)
    template.checkin_code = ""
    db.session.commit()
    return jsonify({"success": True, "message": "签到已关闭"})


@admin_questionnaires_bp.route("/api/admin/questionnaire/<questionnaire_id>/checkin/public", methods=["GET","POST"])
@require_admin
def public_checkin_display(questionnaire_id):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None or _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    if request.method == "GET":
        ticket = attendance.public_ticket(template, request.args.get("session") or _requested_slot(template))
        if ticket is None:
            return attendance.reject("该场次的公开签到码已关闭")
        return jsonify(success=True, **ticket)
    error = _prepare_checkin(template)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    slot, enabled = _requested_slot(template), data.get("enabled")
    if not isinstance(slot, str) or type(enabled) is not bool:
        return attendance.reject("请选择场次和公开签到状态")
    current = attendance.round_for(template, slot)
    if not current:
        return attendance.reject("请先开启该场次签到")
    if enabled != bool(current["public"]):
        template.checkin_rounds = {**template.checkin_rounds, slot: {
            **current, "public": uuid.uuid4().hex if enabled else ""}}
    db.session.commit()
    return jsonify(success=True, message="公开扫码已开启" if enabled else "公开扫码已关闭")


@admin_questionnaires_bp.post("/api/admin/questionnaire/<questionnaire_id>/checkin/personal")
@require_admin
def scan_personal_ticket(questionnaire_id):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None or _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    data = request.get_json(silent=True) or {}
    error = _prepare_checkin(template)
    if error:
        return error
    slot = _requested_slot(template)
    if not isinstance(slot, str):
        return attendance.reject("请选择核验场次")
    response = attendance.resolve_personal(template, slot, data.get("token"))
    if response is None:
        return attendance.reject("个人码无效、已失效或不属于当前场次，请核对场次后重新扫码")
    if data.get("confirm") is True:
        return jsonify(attendance.record_attendance(response, "personal", g.current_identity["sub"]))
    info = attendance.receipt(response)
    db.session.commit()
    return jsonify(success=True, **info)


@admin_questionnaires_bp.post("/api/admin/questionnaire/response/<response_id>/checkin/confirm")
@require_admin
def confirm_checkin(response_id: str):
    """Manually check in an eligible student at the staff member's selected slot."""
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return attendance.reject("记录不存在")
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None or _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    error = _prepare_checkin(template)
    if error:
        return error
    db.session.refresh(response)
    slot = _requested_slot(template)
    if not attendance.eligible(template, response, slot):
        return attendance.reject("学生未获本场名额或该场次未开放签到")
    return jsonify(attendance.record_attendance(response, "manual", g.current_identity["sub"]))


@admin_questionnaires_bp.post("/api/admin/questionnaire/response/<response_id>/checkin/cancel")
@require_admin
def cancel_checkin(response_id: str):
    """取消学生的签到：清除签到记录，恢复为"未签到"。

    清除凭证和当前签到来源，重新签到需要有效的新凭证或现场确认；
    取消后才能标记缺席（已签到不能直接标记缺席）。
    """
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return attendance.reject("记录不存在")
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None or _forbidden(template):
        return attendance.reject("无权限操作该问卷", 403)
    error = _prepare_checkin(template)
    if error:
        return error
    db.session.refresh(response)
    if not response.checked_in_at:
        return attendance.reject("该学生尚未签到")
    response.checked_in_at = None
    response.checkin_confirmed = False
    response.checkin_method = response.checkin_operator = response.checkin_code = ""
    changed(template)
    db.session.commit()
    return jsonify({"success": True, "message": "已取消签到，该学生可重新签到"})


@admin_questionnaires_bp.post("/api/admin/questionnaire/response/<response_id>/absent")
@require_admin
def toggle_absent(response_id: str):
    """标记/取消缺席：缺席不占名额，候补按顺序自动转正。"""
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return _error("记录不存在")
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None or _forbidden(template):
        return _error("无权限操作该问卷", 403)
    data = request.get_json(silent=True)
    absent = data.get("absent") if isinstance(data, dict) else None
    if type(absent) is not bool:
        return _error("absent 必须是布尔值 true 或 false", 400)
    now = prepare_write(template)
    db.session.refresh(response)
    if absent and response.checked_in_at:
        return attendance.reject("该学生已签到，请先取消签到再标记缺席")
    response.absent = absent
    changed(template, now)
    db.session.commit()
    return jsonify({"success": True, "message": "已标记缺席" if absent else "已取消缺席标记"})


@admin_questionnaires_bp.get("/api/admin/questionnaires/export")
@require_system_admin
def export_all_questionnaires():
    rows = []
    ranks = {}
    for response in QuestionnaireResponse.query.all():
        template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
        if not template:
            continue
        if template.questionnaire_id not in ranks:
            ranks[template.questionnaire_id] = active_rank_map(template.questionnaire_id)
        info = response_payload(response, template, ranks=ranks[template.questionnaire_id])
        if response.status != "active":
            status_text = "已取消"
        elif info["absent"]:
            status_text = "缺席"
        elif info["allocation_failed"]:
            status_text = "失败"
        elif info["needs_session_choices"]:
            status_text = "待补场次"
        elif info["allocation_pending"]:
            status_text = "待统一分配"
        else:
            status_text = "成功" if info["is_selected"] else "候补"
        categories = " > ".join(info["category_preferences"]) or response.intended_category
        type_text = "独立问卷" if template.is_standalone else "活动问卷"
        remark = f"{_activity_name(template.activity_id)} - {template.title} ({status_text}) - 意向类别：{categories}"
        if info["is_selected"] and session_config(template):
            remark += f" - 场次：{info['assigned_session'] or '未命名场次'}"
        rows.append(
            (type_text, response.student_id, response.student_name, response.phone, response.wechat, remark, response.submit_time)
        )
    rows.sort(key=lambda row: row[6], reverse=True)
    filename = f"questionnaires_{questionnaire_now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return xlsx_file_response(filename, "问卷填写记录", ["类型", "学号", "姓名", "手机号", "微信号", "备注", "提交时间"], rows)
