from datetime import timedelta
from itertools import product
from random import Random

import pytest

from backend.models import ActivityQuestionnaire, Student
from backend.services.questionnaires import questionnaire_now, validate_answers
from backend.services.session_allocation import match_sessions


def test_matching_agrees_with_exhaustive_priority_objective():
    rng = Random(19)
    for _ in range(100):
        caps = {s: rng.randint(1, 2) for s in "ABC"}
        choices = [(i, [s for s in caps if rng.randrange(2)]) for i in range(5)]
        overall = rng.randint(1, 5)
        assignments = match_sessions(choices, caps, {}, overall)
        best = max(tuple(bool(v) for v in placement)
                   for placement in product(*[["", *options] for _, options in choices])
                   if sum(map(bool, placement)) <= overall and all(placement.count(s) <= n for s, n in caps.items()))
        assert tuple(i in assignments for i, _ in choices) == best
        assert all(assignments[i] in options for i, options in choices if i in assignments)
        assert all(list(assignments.values()).count(s) <= n for s, n in caps.items())


@pytest.mark.parametrize("mode", ["live", "batch", "deadline"])
def test_sessions_freeze_and_backfill(app, database, seed_legacy_payload, minimal_payload, login, mode):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    admin = {"Authorization": login("system", "adminpass", "admin")}
    student = {"Authorization": login("1001", "pass123", "student")}
    for sid in ("1003", "1004"):
        database.session.add(Student(student_id=sid, name=sid, phone="13800000000", wechat=sid, password_hash="unused"))
    database.session.commit()
    now = questionnaire_now()
    template = {"title": "两场活动", "start_time": (now-timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
                "end_time": (now+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                "custom_questions": [{"question_id":"slot", "question_type":"sessions", "question_text":"可参加的场次",
                                      "options":["A","B"], "capacities":[1,1], "allocation_mode":mode}]}
    qid = client.post("/api/admin/questionnaire/create_template", headers=admin, json=template).json["questionnaire_id"]
    base = f"/api/admin/questionnaire/{qid}/registrations/batch"
    def row(sid, choices):
        return {"student_id": sid, "custom_answers":{"slot":{"answer":choices}}}
    def records():
        result = client.get(f"/api/admin/questionnaire/responses/{qid}", headers=admin).json
        return {r["student_id"]:r for r in result["responses"]}
    assert client.post("/api/student/questionnaire/submit", headers=student,
                       json={"questionnaire_id":qid, **row("1001", ["A","B"])}).json["success"]
    early = (now-timedelta(minutes=30)).isoformat(timespec="minutes")
    assert not client.post(base, headers=admin, json={"rows":[row("1002", ["A"]), row("bad", ["A"])]}).json["success"]
    assert len(records()) == 1
    assert client.post(base, headers=admin, json={"rows":[dict(row("1002", ["A"]), submit_time=early),
                                                         row("1003", ["B"])]}).json["success"]
    t = database.session.get(ActivityQuestionnaire, qid)
    if mode == "batch":
        t.allocation_due = now-timedelta(seconds=1)
        database.session.commit()
    before = records()
    if mode == "deadline":
        assert all(r["allocation_pending"] for r in before.values())
    else:
        assert before["1002"]["assigned_session"] == "A"
        assert before["1001"]["assigned_session"] == "B"
        assert before["1003"]["is_waitlist"]
    t.end_time = now-timedelta(seconds=1)
    database.session.commit()
    # A late batch can be the first request after the cutoff.
    assert client.post(base, headers=admin, json={"rows":[dict(row("1004", ["B"]), submit_time=early)]}).json["success"]
    after = records()
    assert after["1004"]["submit_time"] > early.replace("T", " ")
    assert after["1002"]["assigned_session"] == "A" and after["1001"]["assigned_session"] == "B"
    cancel = f'/api/admin/questionnaire/response/{after["1002"]["response_id"]}/cancel'
    assert client.post(cancel, headers=admin).json["success"]
    after = records()
    assert after["1001"]["assigned_session"] == "B"
    assert not after["1003"]["assigned_session"] and not after["1004"]["assigned_session"]
    # An already seated student's preferences cannot be changed after cutoff.
    edit = f'/api/admin/questionnaire/response/{after["1001"]["response_id"]}'
    assert not client.put(edit, headers=admin, json={"session_choices":["A"]}).json["success"]
    edit = f'/api/admin/questionnaire/response/{after["1003"]["response_id"]}'
    assert client.put(edit, headers=admin, json={"session_choices":["A","B"]}).json["success"]
    assert records()["1003"]["assigned_session"] == "A"


def test_ranking_datetime_and_binary_answers():
    q = {"question_id":"x","question_text":"题","required":True}
    def valid(kind, answer, **settings):
        return validate_answers([{**q, "question_type":kind, **settings}], {"x":{"answer":answer}}) is None
    assert valid("ranking", ["B","A"], options=["A","B"])
    assert not valid("ranking", ["B","B"], options=["A","B"])
    assert valid("datetime", "2028-02-29T09:20")
    assert not valid("datetime", "2026-02-29T09:20")
    assert valid("datetime", "15:30", datetime_mode="time")
    assert valid("datetime", "2028年02月29日", datetime_mode="date", datetime_style="chinese")
    assert valid("datetime", "2028/02", datetime_mode="month", datetime_style="slash")
    assert valid("yes_no", "否")


def test_missing_session_choices_keep_original_priority(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    q = ActivityQuestionnaire(questionnaire_id="multi", title="两场", status="active",
                              start_time=now-timedelta(hours=2), end_time=now+timedelta(hours=1),
                              custom_questions=[{"question_id":"s","question_type":"sessions",
                                  "question_text":"时段","required":True,"options":["A","B"],"capacities":[1,1]}])
    database.session.add(q)
    database.session.commit()
    url = "/api/admin/questionnaire/multi/registrations/batch"
    assert client.post(url, headers=headers, json={"rows":[{"student_id":"1001"},
                       {"student_id":"1002", "custom_answers":{"s":{"answer":["A"]}}}]}).json["success"]
    def roster():
        return {r["student_id"]:r for r in client.get("/api/admin/questionnaire/responses/multi", headers=headers).json["responses"]}
    before = roster()
    assert before["1001"]["needs_session_choices"] and not before["1001"]["is_waitlist"]
    assert before["1002"]["assigned_session"] == "A"
    rid = before["1001"]["response_id"]
    assert client.put(f"/api/admin/questionnaire/response/{rid}", headers=headers, json={"session_choices":["A"]}).json["success"]
    after = roster()
    assert after["1001"]["submit_time"] == before["1001"]["submit_time"]
    assert after["1001"]["assigned_session"] == "A" and after["1002"]["is_waitlist"]
