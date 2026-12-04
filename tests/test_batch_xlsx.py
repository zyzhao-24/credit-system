"""Round-trip the actual downloadable templates, including rejection before writes."""

import json
from datetime import timedelta

from backend.models import ActivityQuestionnaire, Entry, QuestionnaireResponse, Student
from backend.services.session_allocation import session_config
from backend.services.questionnaires import questionnaire_now
from xlsx_upload import downloaded, xlsx_file


def test_workbook_preserves_text_ids_and_rejects_formula_cells(app, database, seed_legacy_payload, minimal_payload, login):
    from io import BytesIO
    from openpyxl import load_workbook

    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization":login("system", "adminpass", "admin")}
    url = "/api/admin/students/batch"
    book = load_workbook(BytesIO(client.get(url + "/template", headers=headers).data))
    sheet = book.active
    assert sheet.column_dimensions["A"].number_format == "@"
    sheet.append(["00042", "学生", "secret-test-password"])
    sheet.append(["00043", "=1+1", "secret-test-password"])
    buf = BytesIO()
    book.save(buf)
    buf.seek(0)
    rejected = client.post(url, headers=headers, data={"file": (buf,"测试.xlsx")})
    assert rejected.status_code == 400 and "第 3 行" in rejected.json["message"]
    assert database.session.get(Student, "00042") is None
    sheet.delete_rows(3)
    buf = BytesIO()
    book.save(buf)
    book.close()
    buf.seek(0)
    assert client.post(url, headers=headers, data={"file":(buf,"测试.xlsx")}).json["success"]
    assert database.session.get(Student, "00042").name == "学生"


def test_all_batch_headers_are_exact(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    headers = {"Authorization": login("system", "adminpass", "admin")}
    client = app.test_client()
    now = questionnaire_now()
    q = ActivityQuestionnaire(questionnaire_id="batch", title="测试", start_time=now-timedelta(days=1),
                              end_time=now+timedelta(days=1), custom_questions=[
                                  {"question_id":"first","question_text":"测试题目","question_type":"text"}])
    database.session.add(q)
    database.session.commit()
    targets = ["/api/admin/students/batch","/api/admin/questionnaire/batch/registrations/batch",
               *[f"/api/admin/records/record-1/batch/{mode}" for mode in ("add","checkin","update")]]
    before = (Student.query.count(), Entry.query.count(), QuestionnaireResponse.query.count())
    for url in targets:
        selection = ["1001"] if url.endswith("/update") else None
        head = downloaded(client, url, headers, selection)[0]
        for bad in [head[1:], head + ["附加"], [head[1],head[0],*head[2:]],
                    [" "+head[0], *head[1:]], [head[0]+" ", *head[1:]],
                    [head[0],head[0],*head[2:]], [head[0].lower()+"x", *head[1:]], head+[""]]:
            response = client.post(url, headers=headers, data={"file":xlsx_file(bad, [["1001"]])})
            assert response.status_code == 400
            assert not response.json["success"] and "表头不一致" in response.json["message"]
        assert not client.post(url, headers=headers, json={"rows":[]}).json["success"]
    assert before == (Student.query.count(), Entry.query.count(), QuestionnaireResponse.query.count())


def test_selected_update_roundtrip_and_stale_original(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("admin", "adminpass", "admin")}
    url = "/api/admin/records/record-1/batch/update"
    header, *rows = downloaded(client, url, headers, ["1001"])
    assert len(rows) == 2
    first, second = rows
    first[-2] = "3.5"
    second[-1] = "文体活动"
    def upload(selected):
        return client.post(url, headers=headers, data={"file":xlsx_file(header,rows),
                           "student_ids": json.dumps(selected)}).json
    assert not upload(["1002"])["success"]
    result = upload(["1001"])
    assert result["success"] and result["updated"] == 2
    assert database.session.get(Entry,int(first[0])).credits == 3.5
    assert database.session.get(Entry,int(second[0])).categories == ["文体活动"]
    assert not upload(["1001"])["success"]


def test_registration_question_columns_and_excel_datetime(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    q = ActivityQuestionnaire(questionnaire_id="survey", title="顺位", start_time=now-timedelta(days=1),
                              end_time=now+timedelta(days=1), custom_questions=[
                                  {"question_id":"q1","question_text":"排序题","question_type":"ranking",
                                   "required":True,"options":["A","B"]}])
    database.session.add(q)
    database.session.commit()
    url = "/api/admin/questionnaire/survey/registrations/batch"
    head, = downloaded(client,url,headers)
    assert client.post(url, headers=headers, data={"file":xlsx_file(head,[["1002",now.replace(microsecond=0),'["B","A"]']])}).json["success"]
    assert QuestionnaireResponse.query.filter_by(student_id="1002").one().custom_answers == {"q1":{"answer":["B","A"]}}
    q.custom_questions = [{**q.custom_questions[0],"question_id":"q2"}]
    database.session.commit()
    result = client.post(url, headers=headers, data={"file":xlsx_file(head,[["1001","",'["A","B"]']])}).json
    assert not result["success"] and "表头不一致" in result["message"]


def test_compact_answers_round_trip_and_workbook_styles(app, database, seed_legacy_payload, minimal_payload, login):
    from io import BytesIO
    from openpyxl import load_workbook
    from backend.models import Record

    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    # Punctuation and embedded quotes must survive both directions.
    options = ['甲、乙', '选"丙"']
    slots = [{"id": sid, "name": name, "capacity": 0, "record_id": "record-1", "time": ""}
             for sid, name in [("A","上午"), ("B","下午"), ("C","下午")]]
    questions = [{"question_id": kind, "question_text": "选项", "question_type": kind, "options": options}
                 for kind in ("multiple_choice", "ranking", "single_choice")]
    scalars = {"text":"001", "textarea":"第一行\n第二行", "number":"2.5", "yes_no":"是",
               "rating":"4", "date":"2026-12-01", "datetime":"2026-12-01T09:30"}
    questions.extend({"question_id": kind, "question_text": kind, "question_type": kind} for kind in scalars)
    q = ActivityQuestionnaire(questionnaire_id="compact", activity_id="activity-1", title="表格测试", sessions=slots,
                              custom_questions=questions, start_time=now-timedelta(days=1), end_time=now+timedelta(days=1))
    database.session.add(q)
    database.session.commit()
    url = "/api/admin/questionnaire/compact/registrations/batch"
    template = load_workbook(BytesIO(client.get(url + "/template", headers=headers).data)).active
    head = [c.value for c in template[1]]
    assert head[:4] == ["学号", "报名时间", "场次志愿", "意向学分类别"]
    assert len(head) == len(set(head)) == 4 + len(questions)
    assert "B：下午" in template["C1"].comment.text
    cats = list(reversed(database.session.get(Record, "record-1").categories))
    ordered = json.dumps(options[::-1], ensure_ascii=False)
    values = ["1001", "", '["C","上午"]', json.dumps(cats, ensure_ascii=False), ordered, ordered, options[0], *scalars.values()]
    def upload(rows):
        return client.post(url, headers=headers, data={"file":xlsx_file(head, rows)})

    for invalid in ("甲、乙", '["甲",3]', '{"rank":1}', '["C","C"]'):
        bad = [*values]
        bad[0], bad[2] = "1002", invalid
        response = upload([values, bad])
        assert not response.json["success"] and "第 3 行" in response.json["message"]
        assert QuestionnaireResponse.query.filter_by(questionnaire_id="compact").count() == 0

    assert upload([values]).json["success"]
    report = load_workbook(BytesIO(client.get("/api/admin/questionnaire/responses/compact/export", headers=headers).data)).active
    assert template.freeze_panes == report.freeze_panes == "A2" and template.auto_filter.ref and report.auto_filter.ref
    assert template["A1"].fill.fgColor.rgb == report["A1"].fill.fgColor.rgb
    assert template["A1"].font.bold and report["A1"].font.bold
    report_header, result_row = report.values
    output = dict(zip(report_header, result_row))
    assert json.loads(output["场次志愿"]) == ["C","上午"] and json.loads(output["意向学分类别"]) == cats
    # Copy by identical column headers from an export into a fresh import template.
    assert upload([["1002", *[output[label] for label in head[1:]]]]).json["success"]
    row = QuestionnaireResponse.query.filter_by(questionnaire_id="compact", student_id="1002").one()
    assert row.session_choices == ["C","A"] and row.category_preferences == cats
    expected = {**scalars, "multiple_choice": options[::-1], "ranking": options[::-1], "single_choice": options[0]}
    assert row.custom_answers == {kind: {"answer": value} for kind, value in expected.items()}


def test_checked_in_import_rechecks_eligibility(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    q = ActivityQuestionnaire(questionnaire_id="check", activity_id="activity-1", record_id="record-1", title="活动",
                              start_time=now-timedelta(hours=1), end_time=now+timedelta(hours=1))
    database.session.add(q)
    database.session.flush()
    student = database.session.get(Student,"1002")
    registration = QuestionnaireResponse(response_id="r", questionnaire_id=q.questionnaire_id,
                       student_id=student.student_id,student_name=student.name, submit_time=now,
                       checked_in_at=now, assigned_session=session_config(q)["slots"][0]["id"])
    database.session.add(registration)
    database.session.commit()
    url = "/api/admin/records/record-1/batch/checkin"
    head, row = downloaded(client,url,headers)
    assert row[:2] == ["1002",student.name]
    row[2] = "2.5"
    def upload():
        return client.post(url, headers=headers, data={"file":xlsx_file(head,[row])}).json
    registration.checked_in_at = None
    database.session.commit()
    assert not upload()["success"]
    registration.checked_in_at = now
    database.session.commit()
    assert upload()["added"] == 1
    entry = Entry.query.filter_by(student_id="1002",record_id="record-1").one()
    assert entry.credits == 2.5 and entry.categories == entry.record.categories
    assert not upload()["success"]
