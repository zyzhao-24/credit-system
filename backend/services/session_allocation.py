"""Capacity-constrained matching in registration order, with durable deadline locks."""


from datetime import datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy.orm import load_only

from backend.extensions import db
from backend.models import Activity, ActivityQuestionnaire, QuestionnaireResponse, Record
from backend.services.questionnaires import questionnaire_now


def session_question(questions):
    return next((question for question in questions or [] if question["question_type"] == "sessions"), None)


def default_config(owner=None):
    slot_id = str(uuid5(NAMESPACE_URL, f"credit-system/{owner}/default")) if owner else str(uuid4())
    return {"slots": [{"id": slot_id, "name": "", "time": "", "record_id": "", "capacity": 0}]}


def session_config(template):
    slots = template.sessions
    if not slots:
        slots = default_config(template.questionnaire_id)["slots"]
        slots[0]["record_id"] = template.record_id or ""
    normalized = []
    for index, slot in enumerate(slots):
        item = {"name": "", "time": "", "capacity": 0, "record_id": "", **slot}
        if not item.get("id"):
            item["id"] = str(uuid5(NAMESPACE_URL, f"{template.questionnaire_id}/legacy/{index}"))
        if len(slots) == 1 and not item["record_id"]:
            item["record_id"] = template.record_id or ""
        normalized.append(item)
    return {"slots": normalized}


def validate_config(config, activity_id=None, *, locked_slots=()):
    if not isinstance(config, dict):
        return "场次设置格式无效"
    slots = config.get("slots")
    if not isinstance(slots, list) or not slots:
        return "请配置至少一个场次（可以是单个未命名场次）"
    ids = set()
    settings = []
    for item in slots:
        s = dict(item) if isinstance(item, dict) else item
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or type(s.get("capacity")) is not int:
            return "请提供场次名称和整数名额"
        name = s["name"]
        slot_id = s.setdefault("id", str(uuid4()))
        if not isinstance(slot_id, str) or not slot_id.strip() or slot_id in ids or len(slot_id) > 80:
            return "场次 ID 无效或重复"
        ids.add(slot_id)
        if name != name.strip() or (not name and len(slots) > 1 and slot_id not in locked_slots):
            return "多个场次请分别填写名称"
        if s["capacity"] < 0:
            return "场次人数须为非负整数，0 表示不限"
        when = s.setdefault("time", "")
        if not isinstance(when, str):
            return "场次时间无效"
        if when:
            try:
                parsed = datetime.strptime(when, "%Y-%m-%dT%H:%M")
                if parsed.strftime("%Y-%m-%dT%H:%M") != when:
                    return "请填写精确到分钟的北京时间"
            except ValueError:
                return "场次时间无效"
        rid = s.setdefault("record_id", "")
        if not isinstance(rid, str):
            return "绑定记录无效"
        if rid:
            record = db.session.get(Record, rid)
            if record is None or record.activity_id != activity_id:
                return "场次只能绑定本活动的记录"
        settings.append({field: s[field] for field in ("id", "name", "time", "record_id", "capacity")})
    config["slots"] = settings
    return None


def ranked_sessions(template, data, *, allow_missing=False):
    config = session_config(template)
    choices = data.get("session_choices", [])
    names = [s["id"] for s in config["slots"]] if config else []
    if not isinstance(choices, list) or any(not isinstance(v, str) or v not in names for v in choices) or len(set(choices)) != len(choices):
        return [], "场次志愿无效或重复"
    if len(names) == 1:
        return names, None
    if names and not choices and not allow_missing:
        return [], "请按志愿顺序选择至少一个可参加的场次"
    return choices, None


def checkin_enabled(template, row):
    config = session_config(template)
    if not config:
        return bool(template.checkin_open)
    return bool(row.assigned_session and row.assigned_session in (template.open_sessions or []))


def occupied_seats(template, *, before=None):
    """Count occupied seats; for a student's turn, include fixed seats and earlier admissions."""
    model = QuestionnaireResponse
    query = db.session.query(model.assigned_session, db.func.count()).filter_by(
        questionnaire_id=template.questionnaire_id, status="active", absent=False
    ).filter(model.assigned_session != "")
    if before is not None and not _closed(template, questionnaire_now()):
        query = query.filter(db.or_(
            model.checked_in_at.isnot(None),
            model.submit_time < before.submit_time,
            db.and_(model.submit_time == before.submit_time, model.response_pk < before.response_pk),
        ))
    return dict(query.group_by(model.assigned_session).all())


def checked_in_seats(template):
    model = QuestionnaireResponse
    return dict(db.session.query(model.assigned_session, db.func.count()).filter_by(
        questionnaire_id=template.questionnaire_id, status="active"
    ).filter(model.assigned_session != "", model.checked_in_at.isnot(None)).group_by(model.assigned_session).all())


def session_counts(template, counts=None):
    config = session_config(template)
    if not config:
        return []
    if counts is None:
        counts = occupied_seats(template)
    result = []
    for slot in config["slots"]:
        record = db.session.get(Record, slot["record_id"]) if slot["record_id"] else None
        result.append({**slot, "assigned": counts.get(slot["id"], 0),
                       "record_name": record.record_name if record else "",
                       "categories": list(record.categories) if record else [],
                       "checkin_open": slot["id"] in (template.open_sessions or []),
                       "public_checkin": bool((template.checkin_rounds or {}).get(slot["id"], {}).get("public"))})
    return result


def match_sessions(candidates, capacities, fixed, maximum=0):
    """In registration order, choose the first acceptable slot with a vacancy."""
    assigned = dict(fixed)
    remaining = {slot: limit if limit > 0 else float("inf") for slot, limit in capacities.items()}
    for slot in fixed.values():
        if slot in remaining:
            remaining[slot] -= 1
    for person, preferences in candidates:
        if maximum and len(assigned) >= maximum:
            break
        if person in assigned:
            continue
        for slot in preferences:
            if remaining.get(slot, 0) > 0:
                assigned[person] = slot
                remaining[slot] -= 1
                break
    return assigned


def lock_template(template):
    # SQLite acquires its writer lock before reading preferences or changing rows.
    ActivityQuestionnaire.query.filter_by(questionnaire_id=template.questionnaire_id).update(
        {ActivityQuestionnaire.version: ActivityQuestionnaire.version}, synchronize_session=False
    )
    db.session.refresh(template)


def _closed(template, now):
    return now > template.end_time


def _assign(template, config, now, *, preserve_existing=False):
    model = QuestionnaireResponse
    responses = (model.query.filter_by(questionnaire_id=template.questionnaire_id)
                 .options(load_only(model.response_id, model.session_choices, model.assigned_session, model.status,
                                    model.absent, model.checked_in_at, model.checkin_code))
                 .order_by(model.submit_time, model.response_pk).populate_existing().all())
    active = [row for row in responses if row.status == "active" and not row.absent]
    slots = config["slots"]
    caps = {s["id"]: s["capacity"] for s in slots}
    for row in active:
        if row.checked_in_at:
            continue
        choices = [slots[0]["id"]] if len(slots) == 1 else [s for s in row.session_choices or [] if s in caps]
        if row.session_choices != choices:
            row.session_choices = choices
    choices = [(row.response_id, row.session_choices or []) for row in active]
    closed = _closed(template, now)
    keep_roster = preserve_existing or closed
    fixed = {row.response_id: row.assigned_session for row in active
             if row.assigned_session and (row.checked_in_at or (keep_roster and row.assigned_session in caps))}
    assigned = match_sessions(choices, caps, fixed, template.max_participants)
    for row in responses:
        slot = assigned.get(row.response_id, "")
        if row.assigned_session != slot:
            row.checkin_code = ""
        row.assigned_session = slot
    template.allocation_due = None


def prepare_write(template):
    """Read the current schedule and roster under the SQLite writer lock."""
    lock_template(template)
    return questionnaire_now()


def changed(template, now=None):
    question = session_config(template)
    if not question:
        template.allocation_due = None
        return
    now = now or questionnaire_now()
    _assign(template, question, now)


def migrate_legacy_sessions(*, commit=True):
    """Copy each questionnaire's effective settings once; keep historical snapshots intact."""
    pending = ActivityQuestionnaire.query.filter(ActivityQuestionnaire.sessions.is_(None)).all()
    for template in pending:
        old = session_question(template.custom_questions)
        activity = db.session.get(Activity, template.activity_id) if template.activity_id else None
        archived = template.archived_session_config or {}
        slots = archived.get("slots") or (activity.legacy_sessions if activity else None)
        if old:
            by_name = {name: str(uuid5(NAMESPACE_URL, f"credit-system/{template.questionnaire_id}/{name}")) for name in old["options"]}
            slots = [{"id": by_name[name], "name": name, "capacity": cap, "time": "",
                      "record_id": template.record_id or ""} for name, cap in zip(old["options"], old["capacities"])]
            qid = old["question_id"]
            from backend.services.questionnaires import template_body
            template.body = [[{"type": "field", "field": "session"} if part.get("question_id") == qid else part
                              for part in paragraph] for paragraph in template_body(template)]
            template.custom_questions = [q for q in template.custom_questions if q["question_id"] != qid]
            for row in QuestionnaireResponse.query.filter_by(questionnaire_id=template.questionnaire_id):
                row.session_choices = [by_name[v] for v in (row.custom_answers or {}).get(qid, {}).get("answer", []) if v in by_name]
                if row.assigned_session in by_name:
                    row.assigned_session = by_name[row.assigned_session]
        template.sessions = [dict(s) for s in (slots or default_config(template.questionnaire_id)["slots"])]
        if len(template.sessions) == 1 and template.record_id and not template.sessions[0].get("record_id"):
            template.sessions = [{**template.sessions[0], "record_id": template.record_id}]
        valid_ids = {s["id"] for s in template.sessions}
        if template.open_sessions is None or (not slots and template.checkin_open):
            template.open_sessions = sorted(valid_ids) if template.checkin_open else []
        else:
            template.open_sessions = [key for key in template.open_sessions if key in valid_ids]
        template.checkin_open = bool(template.open_sessions)
        _assign(template, session_config(template), questionnaire_now(), preserve_existing=True)
    deferred = ActivityQuestionnaire.query.filter(ActivityQuestionnaire.allocation_due.isnot(None)).all()
    for template in deferred:
        changed(template)
    if (pending or deferred) and commit:
        db.session.commit()
