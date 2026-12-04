from xlsx_upload import post_registrations
from datetime import timedelta

from backend.models import Activity, ActivityQuestionnaire, QuestionnaireResponse, Student
from backend.services.questionnaires import questionnaire_now, validate_answers
from backend.services.session_allocation import match_sessions


def test_greedy_priority_never_moves_earlier_student_for_later_student():
    seats = {"A": 1, "B": 1}
    assert match_sessions([(1, ["A", "B"]), (2, ["A"])], seats, {}, 0) == {1: "A"}
    assert match_sessions([(1, ["B", "A"]), (2, ["B", "A"])], seats, {}, 0) == {1: "B", 2: "A"}
    assert match_sessions([(1, ["A"]), (2, ["A", "B"])], seats, {2: "A"}, 0) == {2: "A"}


def test_slot_ids_categories_checkin_and_manual_credit_defaults(app, database, seed_legacy_payload, minimal_payload, login):
    from backend.models import Entry, Record

    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    admin = {"Authorization":login("system","adminpass","admin")}
    students = [{"Authorization":login(i,p,"student")} for i,p in [("1001","pass123"),("1002","pass456")]]
    r1 = database.session.get(Record,"record-1")
    r2 = Record(record_id="rec-2", activity_id="activity-1", record_name="补充记录")
    r2.categories = ["文体活动","学业发展"]
    database.session.add(r2)
    database.session.commit()
    slots = [{"id":sid, "name":name, "time":"2026-12-05T09:00", "record_id":rid, "capacity":0}
             for sid,name,rid in [("A","上午","record-1"),("B","下午","rec-2")]]
    now = questionnaire_now()
    definition = {"title":"场次", "activity_id":"activity-1", "sessions":slots, "custom_questions":[],
                  "start_time":(now-timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                  "end_time":(now+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")}
    def save_slots():
        return client.put("/api/admin/questionnaire/template/test-slots", headers=admin, json=definition).json
    q = ActivityQuestionnaire(questionnaire_id="test-slots", activity_id="activity-1", title="场次", sessions=slots,
                              start_time=now-timedelta(hours=1),end_time=now+timedelta(hours=1))
    database.session.add(q)
    database.session.commit()
    assert not client.put("/api/admin/activities", headers=admin, json={"activity_id":"activity-1","sessions":slots}).json["success"]
    def submit(h, choices, prefs):
        return client.post("/api/student/questionnaire/submit", headers=h, json={
            "questionnaire_id":"test-slots","session_choices":choices,"category_preferences":prefs}).json
    assert not submit(students[1], [], [])["success"]
    assert not submit(students[1], ["B"], ["学业发展"])["success"]
    assert not submit(students[1], ["B"], list(r1.categories))["success"]
    assert submit(students[1], ["B"], ["学业发展","文体活动"])["success"]
    assert submit(students[0], ["A","B"], list(r1.categories))["success"]
    slots[1]["name"] = "下午调整"
    assert save_slots()["success"]
    def checkin(action, slot):
        return client.post(f"/api/admin/questionnaire/test-slots/checkin/{action}", headers=admin, json={"session":slot}).json
    assert checkin("open","B")["success"]
    rows = client.get("/api/admin/questionnaire/responses/test-slots",headers=admin).json["responses"]
    a,b = sorted(rows,key=lambda r:r["student_id"])
    assert not a["slot_checkin_open"] and b["slot_checkin_open"] and b["assigned_session"] == "下午调整"
    assert checkin("open","A")["success"]
    assert checkin("close","A")["success"]
    personal = client.post("/api/student/questionnaire/test-slots/checkin/personal", headers=students[1]).json["token"]
    assert client.post("/api/admin/questionnaire/test-slots/checkin/personal", headers=admin,
                       json={"session":"B", "token":personal, "confirm":True}).json["success"]
    assert not client.get("/api/admin/records/record-1/checked_in_missing",headers=admin).json["students"]
    suggested = client.get("/api/admin/records/rec-2/checked_in_missing",headers=admin).json["students"][0]
    assert suggested["student_id"] == "1002" and suggested["categories"] == list(r2.categories)
    assert "intended_category" not in suggested
    entry = client.post("/api/admin/entries",headers=admin,json={"record_id":"rec-2","student_id":"1002","credits":1}).json
    assert database.session.get(Entry,entry["entry_id"]).categories == list(r2.categories)
    # Reusing option IDs on another questionnaire must not share seats or check-in gates.
    assert client.put("/api/admin/questionnaire/template/test-slots", headers=admin, json={
        "start_time": (now-timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
        "end_time": (now-timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")}).json["success"]
    slots[0]["capacity"] = 1
    other = client.post("/api/admin/questionnaire/create_template", headers=admin, json={
        "activity_id":"activity-1","title":"补充报名","sessions":slots,"start_time":definition["start_time"],
        "end_time":definition["end_time"]}).json["questionnaire_id"]
    database.session.add(Student(student_id="1009", name="补录", phone="13800000009",wechat="t",password_hash="unused"))
    database.session.commit()
    bulk = f"/api/admin/questionnaire/{other}/registrations/batch"
    assert post_registrations(client, bulk, headers=admin, rows=[{"student_id":"1002","session_choices":["B"]}]).json["success"]
    assert post_registrations(client, bulk, headers=admin, rows=[{"student_id":"1009","session_choices":["A"]}]).json["success"]
    rows = client.get(f"/api/admin/questionnaire/responses/{other}", headers=admin).json["responses"]
    assert {r["assigned_session_id"] for r in rows} == {"A","B"}
    assert not any(r["slot_checkin_open"] for r in rows)
    assert checkin("open","A")["success"]
    assert not any(r["slot_checkin_open"] for r in client.get(f"/api/admin/questionnaire/responses/{other}",headers=admin).json["responses"])



def test_sessions_freeze_and_backfill(app, database, seed_legacy_payload, minimal_payload, login):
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
                "activity_id":"activity-1","record_id":"record-1","custom_questions":[]}
    config = {"slots":[{"id":"a","name":"A","capacity":1,"record_id":"record-1"},{"id":"b","name":"B","capacity":1,"record_id":"record-1"}]}
    template["sessions"] = config["slots"]
    qid = client.post("/api/admin/questionnaire/create_template", headers=admin, json=template).json["questionnaire_id"]
    base = f"/api/admin/questionnaire/{qid}/registrations/batch"
    def row(sid, choices):
        return {"student_id": sid, "session_choices": [name.lower() for name in choices]}
    def records():
        result = client.get(f"/api/admin/questionnaire/responses/{qid}", headers=admin).json
        return {r["student_id"]:r for r in result["responses"]}
    assert client.post("/api/student/questionnaire/submit", headers=student,
                       json={"questionnaire_id":qid, **row("1001", ["A","B"])}).json["success"]
    early = (now-timedelta(minutes=30)).isoformat(timespec="minutes")
    assert not post_registrations(client, base, headers=admin, rows=[row("1002", ["A"]), row("bad", ["A"])]).json["success"]
    assert len(records()) == 1
    assert post_registrations(client, base, headers=admin, rows=[dict(row("1002", ["A"]), submit_time=early),
                                                         row("1003", ["B"])]).json["success"]
    t = database.session.get(ActivityQuestionnaire, qid)
    before = records()
    assert before["1002"]["assigned_session"] == "A"
    assert before["1001"]["assigned_session"] == "B"
    assert before["1003"]["is_waitlist"] and not before["1003"]["allocation_failed"]
    t.end_time = now-timedelta(seconds=1)
    database.session.commit()
    # A late batch can be the first request after the cutoff.
    assert post_registrations(client, base, headers=admin, rows=[dict(row("1004", ["B"]), submit_time=early)]).json["success"]
    after = records()
    assert after["1004"]["submit_time"] > early.replace("T", " ")
    assert after["1002"]["assigned_session"] == "A" and after["1001"]["assigned_session"] == "B"
    cancel = f'/api/admin/questionnaire/response/{after["1002"]["response_id"]}/cancel'
    assert client.post(cancel, headers=admin).status_code in (404,405)
    assert client.delete(cancel.removesuffix("/cancel"), headers=admin).json["success"]
    after = records()
    assert after["1001"]["assigned_session"] == "B"
    assert not after["1003"]["assigned_session"] and not after["1004"]["assigned_session"]
    # An already seated student's preferences cannot be changed after cutoff.
    edit = f'/api/admin/questionnaire/response/{after["1001"]["response_id"]}'
    assert not client.put(edit, headers=admin, json={"session_choices":["a"]}).json["success"]
    edit = f'/api/admin/questionnaire/response/{after["1003"]["response_id"]}'
    assert client.put(edit, headers=admin, json={"session_choices":["a","b"]}).json["success"]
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


def test_legacy_session_question_migration_is_idempotent(app, database, seed_legacy_payload, minimal_payload):
    from sqlalchemy import text
    from backend import _ensure_schema

    seed_legacy_payload(minimal_payload)
    now = questionnaire_now()
    question = {"question_id":"old","question_type":"sessions","question_text":"选场次",
                "options":["上午","下午"],"capacities":[1,2],"allocation_mode":"deadline"}
    template = ActivityQuestionnaire(questionnaire_id="old", activity_id="activity-1", record_id="record-1",
                                     title="历史问卷", custom_questions=[question], sessions_locked=True,
                                     checkin_open=True, start_time=now-timedelta(days=2),end_time=now-timedelta(days=1))
    database.session.add(template)
    database.session.flush()
    database.session.add(QuestionnaireResponse(response_id="old-row", questionnaire_id="old",student_id="1001",
                         student_name="测试",custom_answers={"old":{"answer":["下午","上午"]}},assigned_session="下午",
                         submit_time=now-timedelta(days=2),template_snapshot={"custom_questions":[question]}))
    database.session.flush()
    database.session.execute(text("UPDATE activities SET sessions=NULL WHERE activity_id='activity-1'"))
    database.session.execute(text("UPDATE activity_questionnaires SET sessions=NULL, open_sessions=NULL WHERE questionnaire_id='old'"))
    database.session.commit()
    _ensure_schema(app)
    database.session.expire_all()
    slots = template.sessions
    assert len(slots) == 2 and all(set(s) == {"id","time","name","record_id","capacity"} for s in slots)
    ids = [s["id"] for s in slots]
    row = QuestionnaireResponse.query.filter_by(response_id="old-row").one()
    assert row.session_choices == ids[::-1] and row.assigned_session == ids[1]
    assert row.template_snapshot["custom_questions"] == [question]
    assert template.open_sessions == ids and template.custom_questions == []
    assert template.body == [[{"type":"field","field":"session"}]]
    _ensure_schema(app)
    database.session.expire_all()
    assert row.assigned_session == ids[1] and row.session_choices == ids[::-1]


def test_missing_session_choices_keep_original_priority(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    slots = [{"id":"a","name":"A","capacity":1,"record_id":"record-1"},{"id":"b","name":"B","capacity":1,"record_id":"record-1"}]
    q = ActivityQuestionnaire(questionnaire_id="multi", activity_id="activity-1", sessions=slots, title="两场", status="active",
                              start_time=now-timedelta(hours=2), end_time=now+timedelta(hours=1))
    database.session.add(q)
    database.session.commit()
    url = "/api/admin/questionnaire/multi/registrations/batch"
    assert post_registrations(client, url, headers=headers, rows=[{"student_id":"1001"},
                       {"student_id":"1002", "session_choices":["a"]}]).json["success"]
    def roster():
        return {r["student_id"]:r for r in client.get("/api/admin/questionnaire/responses/multi", headers=headers).json["responses"]}
    before = roster()
    assert before["1001"]["needs_session_choices"] and not before["1001"]["is_waitlist"]
    assert before["1002"]["assigned_session"] == "A"
    rid = before["1001"]["response_id"]
    assert client.put(f"/api/admin/questionnaire/response/{rid}", headers=headers, json={"session_choices":["a"]}).json["success"]
    after = roster()
    assert after["1001"]["submit_time"] == before["1001"]["submit_time"]
    assert after["1001"]["assigned_session"] == "A" and after["1002"]["is_waitlist"]
