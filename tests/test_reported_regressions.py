import json
from datetime import datetime, timedelta, timezone
from io import BytesIO

from openpyxl import load_workbook

from backend.models import ActivityQuestionnaire, Entry, QuestionnaireResponse, Record, Student
from backend.services.questionnaires import questionnaire_now, template_snapshot
from xlsx_upload import downloaded, xlsx_file


def test_dates_are_the_only_opening_condition(app, database, seed_legacy_payload, minimal_payload, login, monkeypatch):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    admin = {"Authorization": login("system", "adminpass", "admin")}
    student = {"Authorization": login("1001", "pass123", "student")}
    start = questionnaire_now().replace(microsecond=0)
    end = start + timedelta(minutes=10)
    for key in ("old", "other"):
        database.session.add(ActivityQuestionnaire(questionnaire_id=key, activity_id="activity-1",
            title=key, start_time=start, end_time=end, status="closed", sessions_locked=True))
    database.session.commit()
    template = database.session.get(ActivityQuestionnaire, "old")

    for instant, expected in [(start-timedelta(seconds=1), "scheduled"), (start, "open"),
                              (end, "open"), (end+timedelta(seconds=1), "ended")]:
        for module in ("backend.api.admin_questionnaires", "backend.api.questionnaires",
                       "backend.services.session_allocation", "backend.services.questionnaires"):
            monkeypatch.setattr(module + ".questionnaire_now", lambda: instant)
        available = client.get("/api/student/questionnaires/available", headers=student).json["questionnaires"]
        assert any(q["questionnaire_id"] == "old" for q in available) == (expected == "open")
        rows = client.get("/api/admin/questionnaires/all", headers=admin).json["questionnaires"]
        assert next(q for q in rows if q["questionnaire_id"] == "old")["registration_state"] == expected
        assert template.status == "closed" and template.sessions_locked

    edit = "/api/admin/questionnaire/template/old"
    for left, right in [(start-timedelta(days=5), start-timedelta(days=4)), (start, end+timedelta(days=1)),
                        (end+timedelta(days=2), end+timedelta(days=3))]:
        window = {"start_time": str(left), "end_time": str(right)}
        assert client.put(edit, headers=admin, json=window).json["success"]
        database.session.expire_all()
        assert (template.start_time, template.end_time, template.version) == (left, right, 1)
    assert not client.put(edit, headers=admin, json={"end_time": str(left)}).json["success"]


def test_record_binding_and_absence_types(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    student = {"Authorization": login("1001", "pass123", "student")}
    now = questionnaire_now().replace(microsecond=0)
    payload = {"title":"记录绑定", "activity_id":"activity-1", "record_id":"record-1",
               "sessions":[{"name":"场次1","capacity":10}], "start_time":str(now-timedelta(days=1)),
               "end_time":str(now+timedelta(days=1))}
    qid = client.post("/api/admin/questionnaire/create_template", headers=headers, json=payload).json["questionnaire_id"]
    q = database.session.get(ActivityQuestionnaire, qid)
    assert q.sessions[0]["record_id"] == "record-1"
    cats = list(database.session.get(Record, "record-1").categories)
    assert len(cats) >= 2 and template_snapshot(q)["record_categories"] == cats
    # Emulate a single-slot questionnaire persisted by the affected release.
    q.sessions = [{**q.sessions[0], "record_id":""}]
    database.session.commit()
    assert template_snapshot(q)["record_categories"] == cats
    assert client.post("/api/student/questionnaire/submit", headers=student, json={"questionnaire_id":qid}).json["success"]
    row = QuestionnaireResponse.query.filter_by(questionnaire_id=qid).one()
    assert row.category_preferences == cats and row.template_snapshot["record_categories"] == cats
    export = client.get(f"/api/admin/questionnaire/responses/{qid}/export", headers=headers)
    book = load_workbook(BytesIO(export.data))
    assert list(book.active.values)[1][5] == " > ".join(cats)
    book.close()
    original = row.assigned_session
    url = f"/api/admin/questionnaire/response/{row.response_id}/absent"
    for body in ({}, {"absent":"false"}, {"absent":"0"}, {"absent":1}, {"absent":None}):
        assert client.post(url, headers=headers, json=body).status_code == 400
        assert not row.absent and row.assigned_session == original
    for value in (True, False):
        assert client.post(url, headers=headers, json={"absent":value}).json["success"]
        assert row.absent == value


def test_credit_name_ambiguity_rolls_back_whole_workbook(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    for sid in ("1001","1002"):
        database.session.get(Student, sid).name = "同名学生"
    database.session.commit()
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    url = "/api/admin/records/record-1/batch/add"
    columns = downloaded(client, url, headers)[0]
    before = [(e.entry_id, e.credits) for e in Entry.query.all()]
    def upload(selections=None):
        form = {"file":xlsx_file(columns, [["3001",2],["同名学生",3]])}
        if selections is not None:
            form["name_selections"] = json.dumps(selections)
        return client.post(url, headers=headers, data=form)

    result = upload()
    assert result.json["ambiguous_names"] == [
        {"line":3, "name":"同名学生", "student_ids":["1001","1002"], "credits":"3"}
    ]
    assert upload({"3":"3001"}).status_code == 400
    assert upload({"2":"1002"}).status_code == 400
    assert [(e.entry_id, e.credits) for e in Entry.query.all()] == before
    confirmed = upload({"3":"1002"})
    assert confirmed.json["success"] and confirmed.json["added"] == 2
    assert Entry.query.filter_by(record_id="record-1",student_id="1002").one().credits == 3
    assert Entry.query.filter_by(record_id="record-1",student_id="3001").one().credits == 2
    assert [(e.entry_id, e.credits) for e in Entry.query.filter_by(student_id="1001")] == [
        (pk, credits) for pk, credits in before if database.session.get(Entry, pk).student_id == "1001"
    ]


def test_export_and_profile_clock(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    student = {"Authorization": login("1001", "pass123", "student")}
    headers = {"Authorization": login("system", "adminpass", "admin")}
    before = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    assert client.put("/api/student/profile", headers=student,
                      json={"phone":"13800000000","wechat":"wx","suggestion":"\x01=文本\x0b\n第二行"}).json["success"]
    stamp = database.session.get(Student, "1001").info_updated_at
    assert before <= stamp <= before + timedelta(seconds=10)
    result = client.get("/api/admin/students/info/export", headers=headers)
    assert result.status_code == 200
    with BytesIO(result.data) as stream:
        book = load_workbook(stream)
        row = next(row for row in book.active.rows if row[0].value == "1001")
        assert row[4].data_type == "s" and row[4].value == "=文本\n第二行"
        book.close()


def test_choice_only_edit_keeps_original_answers_and_version(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    student = {"Authorization": login("1001", "pass123", "student")}
    now = questionnaire_now()
    question = {"question_id":"color", "question_text":"颜色", "question_type":"single_choice",
                "options":["红","蓝"], "required": True}
    template = ActivityQuestionnaire(questionnaire_id="survey", title="志愿", start_time=now-timedelta(hours=1),
        end_time=now+timedelta(hours=1), custom_questions=[question],
        sessions=[{"id": s, "capacity":0, "name":s, "record_id":"", "time":""} for s in ("A","B")])
    database.session.add(template)
    database.session.commit()
    original = {"color":{"answer":"红"}}
    assert client.post("/api/student/questionnaire/submit", headers=student,
                       json={"questionnaire_id":"survey", "session_choices":["A"], "custom_answers":original}).json["success"]
    row = QuestionnaireResponse.query.filter_by(questionnaire_id="survey").one()
    template.custom_questions = [{**question, "options":["蓝","绿"]}]
    template.version = 2
    database.session.commit()
    url = f"/api/student/questionnaire/update/{row.response_id}"
    assert client.put(url, headers=student, json={"session_choices":["B"], "custom_answers":original}).json["success"]
    assert row.assigned_session == "B" and row.custom_answers == original and row.template_version == 1
    assert row.template_snapshot["custom_questions"][0]["options"] == ["红","蓝"]
    assert not client.put(url, headers=student, json={"session_choices":["B"], "custom_answers":{"color":{"answer":"黑"}}}).json["success"]


def test_zero_credit_threshold_and_unallocated_entry(database, seed_legacy_payload, minimal_payload):
    from backend.models import Category, Setting
    from backend.services.credits import calculate_student_credits

    seed_legacy_payload(minimal_payload)
    for category in Category.query.all():
        category.required_credits = 0
    database.session.get(Setting, "total_required_credits").value = "0"
    database.session.commit()
    assert calculate_student_credits("1002")["final_qualified"]
    database.session.add(Entry(record_id="record-1", student_id="1002", credits=3, position=4))
    database.session.commit()
    result = calculate_student_credits("1002")
    assert result["activities"][0]["credits"] == 3 and result["activities"][0]["assigned_category"] is None
    assert result["total_credits"] == 0
