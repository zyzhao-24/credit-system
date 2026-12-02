"""Slot-scoped attendance credentials and a single first-write-wins check-in operation."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time

from flask import current_app, jsonify
from itsdangerous import BadData, URLSafeSerializer

from backend.extensions import db
from backend.models import ActivityQuestionnaire, QuestionnaireResponse
from backend.services.questionnaires import questionnaire_now
from backend.services.ranking import format_datetime
from backend.services.session_allocation import checkin_enabled

PUBLIC_TTL = 5
METHOD_NAMES = {"public": "公开扫码", "personal": "个人码核验", "manual": "手动签到"}


def reject(message, status=200):
    db.session.rollback()
    return jsonify(success=False, message=message), status


def new_round():
    return {"id": secrets.token_urlsafe(16), "public": ""}


def migrate_open_rounds(*, commit=True):
    templates = ActivityQuestionnaire.query.filter(ActivityQuestionnaire.checkin_rounds.is_(None)).all()
    for template in templates:
        template.checkin_rounds = {slot: new_round() for slot in template.open_sessions or []}
    if templates and commit:
        db.session.commit()


def round_for(template, slot):
    if slot not in (template.open_sessions or []):
        return {}
    return (template.checkin_rounds or {}).get(slot, {})


def _serializer(purpose, qid):
    return URLSafeSerializer(current_app.secret_key, salt=f"attendance-v1/{purpose}/{qid}",
                             signer_kwargs={"digest_method": hashlib.sha256})


def _decode(purpose, qid, token):
    if not isinstance(token, str) or not 0 < len(token) <= 2048:
        return None
    try:
        return _serializer(purpose, qid).loads(token)
    except BadData:
        return None


def server_time():
    return time.time()


# Short codes carry only a locator and an 80-bit authenticator. The round,
# slot and account binding are verified using server-side state.
PUBLIC_CODE = re.compile(r"[0-9][A-Z2-7]{16}")
PERSONAL_CODE = re.compile(r"P([1-9A-F][0-9A-F]{0,15})\.([A-Z2-7]{16})")


def _tag(*parts):
    message = json.dumps(parts, separators=(",", ":")).encode()
    key = current_app.secret_key
    digest = hmac.digest(key.encode() if isinstance(key, str) else key, message, "sha256")
    return base64.b32encode(digest[:10]).decode("ascii")


def _public_code(qid, slot, generation, second):
    return str(second % 10) + _tag("public-v2", qid, slot, generation, second)


def public_ticket(template, slot):
    generation = round_for(template, slot).get("public")
    if not generation:
        return None
    now = server_time()
    second = int(now)
    token = _public_code(template.questionnaire_id, slot, generation, second)
    return {"token": token, "issued_at": second, "expires_at": second + PUBLIC_TTL, "server_time": now}


def valid_public_ticket(template, slot, token, received_at):
    generation = round_for(template, slot).get("public")
    if not generation or not isinstance(token, str):
        return False
    if PUBLIC_CODE.fullmatch(token):
        now = int(received_at)
        issued = now - (now - int(token[0])) % 10
        return received_at - issued < PUBLIC_TTL and hmac.compare_digest(
            token, _public_code(template.questionnaire_id, slot, generation, issued))
    # Previously displayed links remain valid for their original five seconds.
    payload = _decode("public", template.questionnaire_id, token)
    return bool(generation and isinstance(payload, list) and len(payload) == 3
                and payload[:2] == [slot, generation] and type(payload[2]) is int
                and 0 <= received_at - payload[2] < PUBLIC_TTL)


def personal_ticket(template, response):
    slot = response.assigned_session
    generation = round_for(template, slot).get("id")
    if not generation or not eligible(template, response, slot) or response.checked_in_at:
        return None
    if len(response.checkin_code or "") < 24:
        response.checkin_code = secrets.token_urlsafe(24)
    tag = _tag("personal-v2", template.questionnaire_id, slot, generation,
               response.response_id, response.checkin_code)
    return f"P{response.response_pk:X}.{tag}"


def resolve_personal(template, slot, token):
    generation = round_for(template, slot).get("id")
    if not generation or not isinstance(token, str):
        return None
    compact = PERSONAL_CODE.fullmatch(token)
    if compact:
        pk = int(compact[1], 16)
        if pk > 2**63 - 1:
            return None
        response = db.session.get(QuestionnaireResponse, pk)
        if not response or response.questionnaire_id != template.questionnaire_id or not eligible(template, response, slot):
            return None
        expected = _tag("personal-v2", template.questionnaire_id, slot, generation,
                        response.response_id, response.checkin_code)
        return response if response.checkin_code and hmac.compare_digest(compact[2], expected) else None
    # An already open student screen may still show a signed v1 personal ticket.
    payload = _decode("personal", template.questionnaire_id, token)
    if not generation or not isinstance(payload, list) or len(payload) != 4 or payload[:2] != [slot, generation]:
        return None
    response = QuestionnaireResponse.query.filter_by(questionnaire_id=template.questionnaire_id, response_id=payload[2]).first()
    if not eligible(template, response, slot):
        return None
    if not response.checked_in_at and (not response.checkin_code or not secrets.compare_digest(response.checkin_code, payload[3])):
        return None
    return response


def eligible(template, response, slot):
    return (response is not None and response.status == "active" and not response.absent
            and response.assigned_session == slot and checkin_enabled(template, response))


def receipt(response):
    return {"response_id": response.response_id, "student_id": response.student_id,
            "student_name": response.student_name, "session": response.assigned_session,
            "checked_in_at": format_datetime(response.checked_in_at),
            "checkin_method": response.checkin_method or ("legacy" if response.checked_in_at else ""),
            "checkin_operator": response.checkin_operator or ""}


def record_attendance(response, method, operator):
    """Caller holds the questionnaire writer lock and has validated the slot."""
    already = response.checked_in_at is not None
    if not already:
        response.checked_in_at = questionnaire_now()
        response.checkin_method = method
        response.checkin_operator = operator
        response.checkin_confirmed = True
        # Keep the binding until reset/close so rescans can verify the original receipt.
    info = receipt(response)
    db.session.commit()
    name = METHOD_NAMES.get(info["checkin_method"], "历史签到")
    message = f"已于 {info['checked_in_at']} 通过{name}签到" if already else "签到成功"
    return {"success": True, "message": message, "already_checked_in": already, "checkin_state": "valid", **info}
