"""Student questionnaire registration API."""

from __future__ import annotations

import uuid
from datetime import datetime

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from backend.auth.decorators import require_student
from backend.extensions import db
from backend.models import (
    Activity,
    ActivityQuestionnaire,
    QuestionnaireResponse,
    Student,
)
from backend.services.questionnaires import (
    bound_record,
    record_categories,
    category_order,
    template_body,
    questionnaire_now,
    next_window_change,
    registration_state,
    WINDOW_ERRORS,
    template_snapshot,
    validate_answers,
)
from backend.services.students import registration_profile_complete
from backend.services.session_allocation import changed, checkin_enabled, ranked_sessions, prepare_write
from backend.services import checkin as attendance
from backend.services.ranking import (
    active_rank_map,
    format_datetime,
    response_payload,
    response_status,
    student_capacity,
)


questionnaires_bp = Blueprint("questionnaires", __name__)


def _error(message: str, status: int = 200, **extra):
    return jsonify({"success": False, "message": message, **extra}), status


def _activity_name(activity_id: str) -> str:
    if not activity_id:
        return "独立问卷"
    activity = db.session.get(Activity, activity_id)
    return activity.name if activity else "未知活动"


@questionnaires_bp.get("/api/student/questionnaires/available")
@require_student
def available_questionnaires():
    now = questionnaire_now()
    student_id = g.current_identity.get("sub")
    templates = ActivityQuestionnaire.query.all()
    result = []
    for template in templates:
        if registration_state(template, now) != "open":
            continue
        active = QuestionnaireResponse.query.filter_by(questionnaire_id=template.questionnaire_id, status="active")
        mine = active.filter_by(student_id=student_id).first()
        ranks = active_rank_map(template.questionnaire_id) if mine else None
        count = len(ranks) if ranks is not None else active.filter_by(absent=False).count()
        rank = ranks.get(mine.response_id, 0) if ranks is not None else 0
        my_status = response_status(mine, template, ranks=ranks) if mine else {}
        record = bound_record(template)
        categories = record_categories(template)
        result.append(
            {
                "questionnaire_id": template.questionnaire_id,
                "activity_id": template.activity_id,
                "title": template.title,
                "activity_name": _activity_name(template.activity_id),
                "record_id": record.record_id if record else "",
                "record_name": record.record_name if record else "",
                "record_categories": categories,
                "start_time": format_datetime(template.start_time),
                "end_time": format_datetime(template.end_time),
                **student_capacity(template, mine, my_status),
                "response_count": count,
                "is_registered": mine is not None,
                "my_rank": rank,
                "session_choices": my_status.get("session_choices", []),
                "absent": my_status.get("absent", False),
                "is_waitlist": my_status.get("is_waitlist", False),
                "allocation_pending": my_status.get("allocation_pending", False),
                "allocation_failed": my_status.get("allocation_failed", False),
                "needs_session_choices": my_status.get("needs_session_choices", False),
                "has_category_question": len(categories) >= 2,
                "custom_questions": template.custom_questions or [],
                "body": template_body(template),
            }
        )
    result.sort(key=lambda item: item["start_time"], reverse=True)
    return jsonify({"success": True, "questionnaires": result, "refresh_in_ms": next_window_change(templates, now)})


@questionnaires_bp.get("/api/student/questionnaires/my_registrations")
@require_student
def my_registrations():
    student_id = g.current_identity.get("sub")
    responses = (
        QuestionnaireResponse.query.filter_by(student_id=student_id)
        .order_by(QuestionnaireResponse.submit_time.desc())
        .all()
    )
    registrations = []
    for response in responses:
        template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
        if template is None:
            continue
        payload = response_payload(response, template)
        payload.update(
            {
                "questionnaire_title": template.title,
                "activity_name": _activity_name(template.activity_id),
                **student_capacity(template, response, payload),
                # 签到是否开启（学生据此显示签到入口）
                "checkin_open": checkin_enabled(template, response),
                "public_checkin": bool(attendance.round_for(template, response.assigned_session).get("public")),
            }
        )
        registrations.append(payload)
    return jsonify({"success": True, "registrations": registrations})


def _submission_result(template, response, now):
    status = response_status(response, template, now=now)
    capacity = student_capacity(template, response, status)
    reasons = {"total_full": "活动总名额已满", "choices_full": "所选场次均已满"}
    if status["is_waitlist"] or status["allocation_failed"]:
        label = "已进入候补" if status["is_waitlist"] else "报名失败"
        message = "；".join([label, *(reasons[r] for r in capacity["allocation_reasons"])])
    elif status["is_selected"]:
        message = f"报名成功，已分配至{status['assigned_session']}"
    else:
        message = "报名信息已保存"
    return jsonify(success=True, message=message, **status, **capacity)


@questionnaires_bp.post("/api/student/questionnaire/submit")
@require_student
def submit_questionnaire():
    student_id = g.current_identity.get("sub")
    student = db.session.get(Student, student_id)
    if student is None:
        return _error("学生不存在，请联系管理员")

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not isinstance(data.get("questionnaire_id"), str):
        return _error("请提供问卷编号", 400)
    questionnaire_id = data["questionnaire_id"].strip()
    custom_answers = data.get("custom_answers", {})
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    now = prepare_write(template)
    state = registration_state(template, now)
    if state != "open":
        return _error(WINDOW_ERRORS[state])

    phone = student.phone
    wechat = student.wechat
    if not registration_profile_complete(student):
        return _error("请先补全注册问卷的手机号和微信号", profile_required=True)
    # 意向类别由绑定记录解析：单类别自动归入，多类别缺省为"无"
    session_choices, error = ranked_sessions(template, data)
    if error:
        return _error(error)
    intended_category, preferences, category_error = category_order(template, data, session_choices)
    if category_error:
        return _error(category_error)
    answer_error = validate_answers(template.custom_questions or [], custom_answers)
    if answer_error:
        return _error(answer_error)

    existing = QuestionnaireResponse.query.filter_by(
        questionnaire_id=questionnaire_id,
        student_id=student_id,
    ).first()
    if existing and existing.status == "active":
        return _error("您已报名此问卷")

    snapshot = template_snapshot(template)
    try:
        if existing:
            existing.checked_in_at = None
            existing.absent = False
            existing.checkin_confirmed = False
            existing.checkin_method = existing.checkin_operator = ""
            existing.checkin_code = ""
            existing.phone = phone
            existing.wechat = wechat
            existing.intended_category = intended_category
            existing.custom_answers = custom_answers
            existing.template_snapshot = snapshot
            existing.template_version = template.version
            existing.submit_time = now
            existing.status = "active"
            target = existing
        else:
            target = QuestionnaireResponse(
                response_id=str(uuid.uuid4()),
                questionnaire_id=questionnaire_id,
                student_id=student_id,
                student_name=student.name,
                phone=phone,
                wechat=wechat,
                intended_category=intended_category,
                custom_answers=custom_answers,
                template_snapshot=snapshot,
                template_version=template.version,
                submit_time=now,
                status="active",
            )
            db.session.add(target)
        target.session_choices = session_choices
        target.category_preferences = preferences
        db.session.flush()
        changed(template, now)
        result = _submission_result(template, target, now)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if QuestionnaireResponse.query.filter_by(questionnaire_id=questionnaire_id, student_id=student_id, status="active").first():
            return _error("您已报名此问卷")
        raise
    return result


@questionnaires_bp.put("/api/student/questionnaire/update/<response_id>")
@require_student
def update_questionnaire_response(response_id: str):
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return _error("记录不存在")
    if response.student_id != g.current_identity.get("sub"):
        return _error("无权限", 403)
    if response.status != "active":
        return _error("已取消的报名无法修改")
    if not registration_profile_complete(g.current_account):
        return _error("请先补全注册问卷的手机号和微信号", profile_required=True)

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return _error("报名数据格式不正确", 400)
    template = db.session.get(ActivityQuestionnaire, response.questionnaire_id)
    if template is None:
        return _error("问卷不存在")
    now = prepare_write(template)
    state = registration_state(template, now)
    if state != "open":
        return _error(WINDOW_ERRORS[state])
    session_choices, error = ranked_sessions(template, data)
    if error:
        return _error(error)
    intended_category, preferences, category_error = category_order(template, data, session_choices)
    if category_error:
        return _error(category_error)
    db.session.refresh(response)
    custom_answers = data.get("custom_answers", response.custom_answers)
    answers_changed = custom_answers != response.custom_answers
    if answers_changed:
        answer_error = validate_answers(template.custom_questions or [], custom_answers)
        if answer_error:
            return _error(answer_error)
    if response.status != "active":
        return _error("已取消的报名无法修改")
    if response.checked_in_at and session_choices != response.session_choices:
        return _error("已签到，请联系管理员取消签到后再修改场次")
    if answers_changed:
        response.template_snapshot = template_snapshot(template)
        response.template_version = template.version
    response.intended_category = intended_category
    response.custom_answers = custom_answers
    response.session_choices = session_choices
    response.category_preferences = preferences
    changed(template, now)
    result = _submission_result(template, response, now)
    db.session.commit()
    return result


@questionnaires_bp.post("/api/student/questionnaire/cancel/<response_id>")
@require_student
def cancel_questionnaire(response_id: str):
    response = QuestionnaireResponse.query.filter_by(response_id=response_id).first()
    if response is None:
        return _error("记录不存在")
    if response.student_id != g.current_identity.get("sub"):
        return _error("无权限", 403)
    if response.status != "active":
        return _error("已取消，无需重复操作")
    now = prepare_write(response.questionnaire)
    db.session.refresh(response)
    state = registration_state(response.questionnaire, now)
    if state != "open":
        return _error(WINDOW_ERRORS[state])
    if response.checked_in_at or response.absent:
        return _error("已有签到或缺席记录，请联系管理员")
    response.checkin_code = ""
    response.status = "cancelled"
    changed(response.questionnaire, now)
    db.session.commit()
    return jsonify({"success": True, "message": "取消成功"})


@questionnaires_bp.before_request
def timestamp_public_scan():
    if request.endpoint in {"questionnaires.checkin", "questionnaires.short_checkin"}:
        g.scan_received_at = attendance.server_time()


@questionnaires_bp.post("/api/student/checkin/public")
@require_student
def short_checkin():
    """Resolve a native camera link only among this student's open registrations."""
    token = (request.get_json(silent=True) or {}).get("token")
    if not isinstance(token, str) or not attendance.PUBLIC_CODE.fullmatch(token):
        return attendance.reject("公开码无效，请重扫")
    candidates = (db.session.query(ActivityQuestionnaire, QuestionnaireResponse.assigned_session)
                  .join(QuestionnaireResponse)
                  .filter(QuestionnaireResponse.student_id == g.current_identity["sub"],
                          QuestionnaireResponse.status == "active", QuestionnaireResponse.absent.is_(False),
                          QuestionnaireResponse.assigned_session != "", ActivityQuestionnaire.checkin_open.is_(True)))
    matches = [template for template, slot in candidates
               if attendance.valid_public_ticket(template, slot, token, g.scan_received_at)]
    if len(matches) != 1:
        return attendance.reject("公开码已过期或与本人的场次不符，请重扫本场大屏")
    return _redeem_public(matches[0], token)


@questionnaires_bp.post("/api/student/questionnaire/<questionnaire_id>/checkin")
@require_student
def checkin(questionnaire_id):
    """Redeem a public ticket against the logged-in student's own allocation."""
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return attendance.reject("问卷不存在")
    return _redeem_public(template, (request.get_json(silent=True) or {}).get("token"))


def _redeem_public(template, token):
    prepare_write(template)
    response = QuestionnaireResponse.query.filter_by(
        questionnaire_id=template.questionnaire_id, student_id=g.current_identity["sub"], status="active"
    ).first()
    if response is None or not attendance.eligible(template, response, response.assigned_session):
        return attendance.reject("您未获本场名额或该场次未开放签到")
    if not attendance.valid_public_ticket(template, response.assigned_session, token, g.scan_received_at):
        return attendance.reject("公开码已过期、已关闭或场次不符，请扫本场大屏上的最新二维码")
    return jsonify(attendance.record_attendance(response, "public", g.current_identity["sub"]))


@questionnaires_bp.post("/api/student/questionnaire/<questionnaire_id>/checkin/personal")
@require_student
def show_personal_ticket(questionnaire_id):
    template = db.session.get(ActivityQuestionnaire, questionnaire_id)
    if template is None:
        return attendance.reject("问卷不存在")
    prepare_write(template)
    response = QuestionnaireResponse.query.filter_by(
        questionnaire_id=questionnaire_id, student_id=g.current_identity["sub"], status="active"
    ).first()
    if not response or not attendance.eligible(template, response, response.assigned_session):
        return attendance.reject("您未获本场名额或该场次未开放签到")
    if response.checked_in_at:
        info = attendance.receipt(response)
        db.session.commit()
        return jsonify(success=True, already_checked_in=True, **info)
    token = attendance.personal_ticket(template, response)
    if not token:
        return attendance.reject("个人码不可用，请刷新场次状态")
    db.session.commit()
    return jsonify(success=True, token=token)
