"""Capacity-constrained matching in registration order, with durable deadline locks."""

from collections import deque
from datetime import timedelta

from sqlalchemy.orm import load_only

from backend.extensions import db
from backend.models import ActivityQuestionnaire, QuestionnaireResponse
from backend.services.questionnaires import questionnaire_now


def session_question(questions):
    return next((question for question in questions or [] if question["question_type"] == "sessions"), None)


def session_counts(template):
    question = session_question(template.custom_questions)
    if not question:
        return []
    rows = (db.session.query(QuestionnaireResponse.assigned_session, db.func.count())
            .filter_by(questionnaire_id=template.questionnaire_id, status="active", absent=False)
            .group_by(QuestionnaireResponse.assigned_session).all())
    counts = dict(rows)
    return [{"name": name, "capacity": cap, "assigned": counts.get(name, 0)}
            for name, cap in zip(question["options"], question["capacities"])]


def match_sessions(candidates, capacities, fixed, maximum=0):
    """Augment the matching for each student without dropping any earlier admission."""
    assigned = dict(fixed)
    occupants = {name: [] for name in capacities}
    for person, slot in fixed.items():
        occupants[slot].append(person)
    choices = dict(candidates)
    for person, acceptable in candidates:
        if person in assigned or not acceptable:
            continue
        if maximum and len(assigned) >= maximum:
            break
        queue = deque([person])
        seen_people = {person}
        via = {}
        free = None
        while queue and free is None:
            current = queue.popleft()
            for slot in choices[current]:
                if slot not in capacities or slot in via:
                    continue
                via[slot] = current
                if len(occupants[slot]) < capacities[slot]:
                    free = slot
                    break
                for other in occupants[slot]:
                    if other not in fixed and other not in seen_people:
                        seen_people.add(other)
                        queue.append(other)
        while free is not None:
            moved = via[free]
            previous = assigned.get(moved)
            if previous is not None:
                occupants[previous].remove(moved)
            occupants[free].append(moved)
            assigned[moved] = free
            free = previous
    return assigned


def lock_template(template):
    # SQLite acquires its writer lock before reading preferences or changing rows.
    ActivityQuestionnaire.query.filter_by(questionnaire_id=template.questionnaire_id).update(
        {ActivityQuestionnaire.version: ActivityQuestionnaire.version}, synchronize_session=False
    )
    db.session.refresh(template)


def _closed(template, now):
    return template.status == "closed" or now > template.end_time


def _assign(template, question, now):
    model = QuestionnaireResponse
    responses = (model.query.filter_by(questionnaire_id=template.questionnaire_id)
                 .options(load_only(model.response_id, model.custom_answers, model.assigned_session, model.status, model.absent))
                 .order_by(model.submit_time, model.response_pk).populate_existing().all())
    active = [row for row in responses if row.status == "active" and not row.absent]
    choices = [(row.response_id, (row.custom_answers or {}).get(question["question_id"], {}).get("answer", []))
               for row in active]
    fixed = {row.response_id: row.assigned_session for row in active
             if template.sessions_locked and row.assigned_session}
    assigned = match_sessions(choices, dict(zip(question["options"], question["capacities"])),
                              fixed, template.max_participants)
    for row in responses:
        row.assigned_session = assigned.get(row.response_id, "")
    template.allocation_due = None
    if _closed(template, now):
        template.sessions_locked = True


def allocation_due(template, now):
    return not template.sessions_locked and (_closed(template, now) or
            (template.allocation_due is not None and now >= template.allocation_due))


def prepare_write(template):
    """Freeze the pre-existing roster before a late mutation can change it."""
    lock_template(template)
    now = questionnaire_now()
    question = session_question(template.custom_questions)
    if question and allocation_due(template, now):
        _assign(template, question, now)
    return now


def changed(template, now=None):
    question = session_question(template.custom_questions)
    if not question:
        template.allocation_due = None
        return
    now = now or questionnaire_now()
    mode = question.get("allocation_mode", "live")
    if template.sessions_locked or _closed(template, now) or mode == "live":
        _assign(template, question, now)
    elif mode == "batch":
        if template.allocation_due is None:
            template.allocation_due = now + timedelta(seconds=30)
    else:
        template.allocation_due = None


def settle_for_read(template):
    if session_question(template.custom_questions) and allocation_due(template, questionnaire_now()):
        prepare_write(template)
        db.session.commit()
