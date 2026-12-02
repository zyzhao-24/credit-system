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
    if template.archived_session_config:
        return template.archived_session_config
    if template.activity_id:
        activity = db.session.get(Activity, template.activity_id)
        if activity and activity.sessions:
            slots = activity.sessions
            if len(slots) == 1 and not slots[0]["record_id"] and template.record_id:
                slots = [{**slots[0], "record_id": template.record_id}]
            return {"slots": slots}
        config = default_config(template.activity_id)
        config["slots"][0]["record_id"] = template.record_id or ""
        return config
    return None


def validate_config(config, activity_id=None):
    if not isinstance(config, dict):
        return "场次设置格式无效"
    slots = config.get("slots")
    if not isinstance(slots, list) or not slots:
        return "请配置至少一个场次（可以是单个未命名场次）"
    ids = set()
    for s in slots:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or type(s.get("capacity")) is not int:
            return "请提供场次名称和整数名额"
        name = s["name"]
        slot_id = s.setdefault("id", str(uuid4()))
        if not isinstance(slot_id, str) or not slot_id.strip() or slot_id in ids or len(slot_id) > 80:
            return "场次 ID 无效或重复"
        ids.add(slot_id)
        if name != name.strip() or (not name and len(slots) > 1):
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


def related_templates(template):
    if not template.activity_id:
        return [template]
    return ActivityQuestionnaire.query.filter_by(activity_id=template.activity_id).all()


def registered_elsewhere(template, student_id):
    if not template.activity_id:
        return False
    return db.session.query(QuestionnaireResponse.response_id).join(ActivityQuestionnaire).filter(
        ActivityQuestionnaire.activity_id == template.activity_id,
        ActivityQuestionnaire.questionnaire_id != template.questionnaire_id,
        QuestionnaireResponse.status == "active", QuestionnaireResponse.student_id == student_id
    ).first() is not None


def checkin_enabled(template, row):
    config = session_config(template)
    if not config:
        return bool(template.checkin_open)
    return bool(row.assigned_session and row.assigned_session in (template.open_sessions or []))


def session_counts(template):
    config = session_config(template)
    if not config:
        return []
    rows = (db.session.query(QuestionnaireResponse.assigned_session, db.func.count())
            .join(ActivityQuestionnaire).filter(
                ActivityQuestionnaire.activity_id == template.activity_id if template.activity_id else ActivityQuestionnaire.questionnaire_id == template.questionnaire_id,
                QuestionnaireResponse.status == "active", QuestionnaireResponse.absent.is_(False))
            .group_by(QuestionnaireResponse.assigned_session).all())
    counts = dict(rows)
    result = []
    for slot in config["slots"]:
        record = db.session.get(Record, slot["record_id"]) if slot["record_id"] else None
        result.append({**slot, "assigned": counts.get(slot["id"], 0),
                       "record_name": record.record_name if record else "",
                       "categories": list(record.categories) if record else [],
                       "checkin_open": slot["id"] in (template.open_sessions or [])})
    return result


def match_sessions(candidates, capacities, fixed, maximum=0, *, groups=None, group_limits=None):
    """In registration order, choose the first acceptable slot with a vacancy."""
    assigned = dict(fixed)
    remaining = capacities.copy()
    for slot in fixed.values():
        remaining[slot] -= 1
    group_counts = {}
    if groups:
        for person in fixed:
            group = groups[person]
            group_counts[group] = group_counts.get(group, 0) + 1
    for person, preferences in candidates:
        if maximum and len(assigned) >= maximum:
            break
        if person in assigned:
            continue
        group = groups[person] if groups else None
        limit = group_limits.get(group, 0) if group_limits else 0
        if limit and group_counts.get(group, 0) >= limit:
            continue
        for slot in preferences:
            if remaining.get(slot, 0) > 0:
                assigned[person] = slot
                remaining[slot] -= 1
                group_counts[group] = group_counts.get(group, 0) + 1
                break
    return assigned


def lock_template(template):
    # SQLite acquires its writer lock before reading preferences or changing rows.
    ActivityQuestionnaire.query.filter_by(questionnaire_id=template.questionnaire_id).update(
        {ActivityQuestionnaire.version: ActivityQuestionnaire.version}, synchronize_session=False
    )
    db.session.refresh(template)


def _closed(template, now):
    return template.status == "closed" or now > template.end_time


def _assign(template, config, now):
    templates = related_templates(template)
    configs = {t.questionnaire_id: session_config(t) for t in templates}
    model = QuestionnaireResponse
    responses = (model.query.filter(model.questionnaire_id.in_(configs))
                 .options(load_only(model.response_id, model.questionnaire_id, model.session_choices, model.assigned_session, model.status, model.absent, model.checked_in_at, model.checkin_code))
                 .order_by(model.submit_time, model.response_pk).populate_existing().all())
    active = [row for row in responses if row.status == "active" and not row.absent]
    caps = {}
    for cfg in configs.values():
        caps.update({s["id"]: s["capacity"] or len(active) for s in cfg["slots"]})
    if template.activity_id:
        activity = db.session.get(Activity, template.activity_id)
        if activity and activity.sessions:
            caps.update({s["id"]: s["capacity"] or len(active) for s in activity.sessions})
    for row in active:
        slots = configs[row.questionnaire_id]["slots"]
        if len(slots) == 1 and row.session_choices != [slots[0]["id"]]:
            row.session_choices = [slots[0]["id"]]
    owners = {t.questionnaire_id:t for t in templates}
    choices = [(row.response_id, row.session_choices or []) for row in active]
    fixed = {row.response_id: row.assigned_session for row in active
             if (owners[row.questionnaire_id].sessions_locked or row.checked_in_at) and row.assigned_session}
    assigned = match_sessions(choices, caps, fixed, groups={r.response_id:r.questionnaire_id for r in active},
                              group_limits={t.questionnaire_id:t.max_participants for t in templates})
    for row in responses:
        slot = assigned.get(row.response_id, "")
        if row.assigned_session != slot:
            row.checkin_code = ""
        row.assigned_session = slot
    from backend.services.questionnaires import assign_checkin_codes
    for t in templates:
        if t.checkin_open:
            assign_checkin_codes(t)
        t.allocation_due = None
        if _closed(t, now):
            t.sessions_locked = True
            t.archived_session_config = configs[t.questionnaire_id]


def allocation_due(template, now):
    return not template.sessions_locked and (_closed(template, now) or
            (template.allocation_due is not None and now >= template.allocation_due))


def prepare_write(template):
    """Freeze the pre-existing roster before a late mutation can change it."""
    lock_template(template)
    now = questionnaire_now()
    question = session_config(template)
    if question and any(allocation_due(t, now) for t in related_templates(template)):
        _assign(template, question, now)
    return now


def changed(template, now=None):
    question = session_config(template)
    if not question:
        template.allocation_due = None
        return
    now = now or questionnaire_now()
    _assign(template, question, now)


def migrate_legacy_sessions(*, commit=True):
    """Upgrade templates once, preserving historical prompts and submission snapshots."""
    pending = ActivityQuestionnaire.query.filter(ActivityQuestionnaire.open_sessions.is_(None)).order_by(
        ActivityQuestionnaire.status.asc(), ActivityQuestionnaire.created_time.desc()).all()
    for template in pending:
        old = session_question(template.custom_questions)
        config = default_config(template.activity_id or template.questionnaire_id)
        config["slots"][0]["record_id"] = template.record_id or ""
        by_name = {}
        if old:
            by_name = {name: str(uuid5(NAMESPACE_URL, f"credit-system/{template.activity_id or template.questionnaire_id}/{name}")) for name in old["options"]}
            config = {"slots": [{"id": by_name[name], "name": name, "capacity": cap, "time": "",
                                 "record_id": template.record_id or ""} for name, cap in zip(old["options"], old["capacities"])]}
        activity = db.session.get(Activity, template.activity_id) if template.activity_id else None
        if activity and activity.sessions is None:
            activity.sessions = config["slots"]
        if (old and not activity) or (activity and (template.status == "closed" or activity.sessions != config["slots"])):
            template.archived_session_config = config
        if old:
            qid = old["question_id"]
            from backend.services.questionnaires import template_body
            template.body = [[{"type": "field", "field": "session"} if part.get("question_id") == qid else part
                              for part in paragraph] for paragraph in template_body(template)]
            template.custom_questions = [q for q in template.custom_questions if q["question_id"] != qid]
            for row in QuestionnaireResponse.query.filter_by(questionnaire_id=template.questionnaire_id):
                row.session_choices = [by_name[v] for v in (row.custom_answers or {}).get(qid, {}).get("answer", []) if v in by_name]
                if row.assigned_session in by_name:
                    row.assigned_session = by_name[row.assigned_session]
        template.open_sessions = [s["id"] for s in config["slots"]] if template.checkin_open else []
        if old and _closed(template, questionnaire_now()) and any(row.assigned_session for row in QuestionnaireResponse.query.filter_by(questionnaire_id=template.questionnaire_id)):
            template.sessions_locked = True
    # Convert all old names to IDs before computing shared activity quotas.
    scopes = {t.activity_id or t.questionnaire_id:t for t in pending}
    for template in scopes.values():
        changed(template)
    missing = Activity.query.filter(Activity.sessions.is_(None)).all()
    for activity in missing:
        activity.sessions = default_config(activity.activity_id)["slots"]
    if (pending or missing) and commit:
        db.session.commit()


def settle_for_read(template):
    if session_config(template) and allocation_due(template, questionnaire_now()):
        prepare_write(template)
        db.session.commit()
