"""Questionnaire ranking and waitlist helpers."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.models import ActivityQuestionnaire, QuestionnaireResponse
from backend.services.legacy_import import DATETIME_FORMAT
from backend.services.questionnaires import registration_state
from backend.services.session_allocation import occupied_seats, session_config, session_counts


def format_datetime(value: datetime | None) -> str:
    return value.strftime(DATETIME_FORMAT) if value else ""


def active_rank_map(questionnaire_id: str) -> dict[str, int]:
    """活动排名：按提交顺序；被管理员标记缺席的报名不占名额，候补按顺序自动转正。"""
    responses = (
        QuestionnaireResponse.query.with_entities(QuestionnaireResponse.response_id)
        .filter_by(questionnaire_id=questionnaire_id, status="active", absent=False)
        .order_by(QuestionnaireResponse.submit_time.asc(), QuestionnaireResponse.response_pk.asc())
        .all()
    )
    return {response.response_id: index for index, response in enumerate(responses, 1)}


def response_status(response: QuestionnaireResponse, questionnaire: ActivityQuestionnaire, now: datetime | None = None, *, ranks: dict[str, int] | None = None) -> dict[str, Any]:
    state = registration_state(questionnaire, now)
    absent = bool(getattr(response, "absent", False))
    if ranks is None:
        ranks = active_rank_map(response.questionnaire_id)
    rank = ranks.get(response.response_id, 0) if response.status == "active" else 0
    ended = state in {"closed", "ended"}
    slots = {s["id"]: s for s in session_config(questionnaire)["slots"]}
    participating = response.status == "active" and not absent
    missing_choices = participating and not response.assigned_session and len(slots) > 1 and not response.session_choices
    is_selected = participating and bool(response.assigned_session)
    unplaced = participating and not is_selected and not missing_choices
    labels = {key: (s["name"] or "未命名场次") for key, s in slots.items()}
    assigned_slot = slots.get(response.assigned_session, {})
    for slot in (response.template_snapshot or {}).get("sessions", []) or []:
        if not isinstance(slot, dict) or not slot.get("id"):
            continue
        labels.setdefault(slot["id"], slot.get("name") or "未命名场次")
        if not assigned_slot and slot["id"] == response.assigned_session:
            assigned_slot = slot
    return {
        "assigned_session_id": response.assigned_session or "",
        "assigned_session_time": assigned_slot.get("time", ""),
        "assigned_record_id": assigned_slot.get("record_id", ""),
        "session_choice_names": [labels.get(i, i) for i in response.session_choices or []],
        "needs_session_choices": missing_choices,
        "allocation_pending": False,
        "assigned_session": labels.get(response.assigned_session, "已移除的场次" if response.assigned_session else ""),
        "session_choices": response.session_choices or [],
        "allocation_failed": unplaced and ended,
        "rank": rank,
        "is_waitlist": unplaced and not ended,
        "is_selected": is_selected,
        "is_ended": ended,
        "registration_open": state == "open",
        "absent": absent,
    }


def student_capacity(template, response=None, status=None):
    counts = occupied_seats(template)
    sessions = session_counts(template, counts)
    assigned = sum(counts.values())
    reasons = []
    if response is not None and status and (status["is_waitlist"] or status["allocation_failed"]):
        # A later registrant may have taken a different slot and filled the
        # total limit. Do not report that as the cause at an earlier turn.
        used = counts if status["is_ended"] else occupied_seats(template, before=response)
        if template.max_participants > 0 and sum(used.values()) >= template.max_participants:
            reasons.append("total_full")
        choices = response.session_choices or ([sessions[0]["id"]] if len(sessions) == 1 else [])
        preferred = [s for s in sessions if s["id"] in choices]
        if preferred and all(s["capacity"] > 0 and used.get(s["id"], 0) >= s["capacity"] for s in preferred):
            reasons.append("choices_full")
    return {"sessions": sessions, "assigned_count": assigned,
            "max_participants": template.max_participants, "allocation_reasons": reasons}


def checkin_state(response: QuestionnaireResponse, status: dict[str, Any]) -> str:
    """签到状态：absent 缺席 / none 未签到 / pending 候补待确认 / valid 已签到。"""
    if response.status != "active":
        return "none"
    if status.get("absent"):
        return "absent"
    if not getattr(response, "checked_in_at", None):
        return "none"
    if status["is_selected"] or getattr(response, "checkin_confirmed", False):
        return "valid"
    return "pending"


def response_payload(response: QuestionnaireResponse, questionnaire: ActivityQuestionnaire, *, ranks: dict[str, int] | None = None) -> dict[str, Any]:
    status = response_status(response, questionnaire, ranks=ranks)
    return {
        "response_id": response.response_id,
        "questionnaire_id": response.questionnaire_id,
        "student_id": response.student_id,
        "student_name": response.student_name,
        "phone": response.phone,
        "wechat": response.wechat,
        "intended_category": response.intended_category,
        "category_preferences": response.category_preferences or ([response.intended_category] if response.intended_category not in ("", "无") else []),
        "custom_answers": response.custom_answers or {},
        "template_snapshot": response.template_snapshot or None,
        "template_version": response.template_version,
        "submit_time": format_datetime(response.submit_time),
        "status": response.status,
        "checked_in_at": format_datetime(getattr(response, "checked_in_at", None)),
        "checkin_method": response.checkin_method or ("legacy" if response.checked_in_at else ""),
        "checkin_operator": response.checkin_operator or "",
        "checkin_confirmed": bool(getattr(response, "checkin_confirmed", False)),
        "checkin_state": checkin_state(response, status),
        **status,
    }
