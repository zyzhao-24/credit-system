from datetime import timedelta
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import text

from backend.models import ActivityQuestionnaire, Student
from backend.services.questionnaires import questionnaire_now, registration_state


def test_basic_registration_and_retryable_mail(app, database, monkeypatch):
    import re
    from backend.models import EmailConfig
    from backend.utils.passwords import client_password_digest
    from mailstub import SENT_MAIL

    client = app.test_client()
    database.session.add(EmailConfig(id=1, student_email_suffix="@test.invalid"))
    database.session.commit()
    base = {"name": "测试", "student_id": "001"}
    assert client.post("/api/student/register/send_code", json=base).json["success"]
    code = re.search(r"\b(\d{6})\b", SENT_MAIL[-1]["body"]).group(1)
    created = client.post("/api/student/register", json={**base, "password": "testpass", "email_code": code})
    assert created.json["success"]
    login = {"username": "001", "user_type": "student", "password": client_password_digest("testpass")}
    with monkeypatch.context() as failed:
        failed.setattr("backend.api.auth.send_totp_binding_email", lambda *_: (False, "测试邮件失败"))
        assert not client.post("/api/auth/token", data=login).json["success"]
    assert database.session.get(Student, "001").totp_secret_encrypted == ""
    assert client.post("/api/auth/token", data=login).json["otp_required"]


def test_legacy_questionnaire_contacts_survive_upgrade(app, database):
    from backend import _ensure_schema

    database.session.add(Student(student_id="0003", name="测试", password_hash="unused", wechat="new"))
    database.session.execute(text("CREATE TABLE registration_questionnaires "
                                  "(student_id, phone, wechat, suggestion, submit_time)"))
    database.session.execute(text("INSERT INTO registration_questionnaires VALUES "
                                  "('0003','13800000003','old','建议','2026-01-01 12:03:00.000000')"))
    database.session.commit()
    _ensure_schema(app)
    _ensure_schema(app)
    student = database.session.get(Student, "0003")
    assert (student.phone, student.wechat, student.suggestion) == ("13800000003", "new", "建议")


def test_partial_import_and_storage(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    student = database.session.get(Student, "1001")
    original = (student.name, student.wechat, student.password_hash)
    book = Workbook()
    book.active.append(["手机号", "学号", "微信号"])
    book.active.append(["13700000001", "1001", ""])
    book.active.append(["13700000002", "0009", ""])
    buf = BytesIO()
    book.save(buf)
    buf.seek(0)
    result = client.post("/api/admin/students/batch", data={"file": (buf, "报名.xlsx")}, headers=headers).json
    assert result["updated"] == 1 and result["added"] == 0 and len(result["errors"]) == 1
    database.session.refresh(student)
    assert (student.name, student.wechat, student.password_hash) == original
    assert student.phone == "13700000001"
    raw_phone = text("SELECT phone FROM students WHERE student_id='1001'")
    assert database.session.scalar(raw_phone).startswith("enc:v1:")
    database.session.execute(text("UPDATE students SET phone='13800000002' WHERE student_id='1001'"))
    database.session.commit()
    runner = app.test_cli_runner()
    for args in ([], ["--apply"], ["--apply"]):
        result = runner.invoke(args=["encrypt-enrollment", *args])
        assert result.exit_code == 0, result.exception
        assert ("enc:v1:" in database.session.scalar(raw_phone)) == bool(args)
        database.session.remove()
    assert "字段数：0" in result.output
    assert database.session.get(Student, "1001").phone == "13800000002"


def test_window_and_required_profile(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    admin = {"Authorization": login("system", "adminpass", "admin")}
    student = {"Authorization": login("1001", "pass123", "student")}
    now = questionnaire_now()
    template = ActivityQuestionnaire(questionnaire_id="window", title="报名", status="active",
                                     start_time=now + timedelta(hours=1), end_time=now + timedelta(hours=2))
    database.session.add(template)
    database.session.commit()
    assert registration_state(template, template.start_time) == "open"
    assert registration_state(template, template.end_time) == "open"
    available = "/api/student/questionnaires/available"
    submit = "/api/student/questionnaire/submit"
    payload = {"questionnaire_id": "window"}
    assert client.get("/api/admin/questionnaires/all", headers=admin).json["questionnaires"][0]["registration_state"] == "scheduled"
    assert not client.get(available, headers=student).json["questionnaires"]
    assert not client.post(submit, json=payload, headers=student).json["success"]
    template.start_time = now - timedelta(hours=1)
    account = database.session.get(Student, "1001")
    account.wechat = ""
    database.session.commit()
    assert client.post(submit, json=payload, headers=student).json["profile_required"]
    client.put("/api/student/profile", json={"phone": "13800000000", "wechat": "wx", "suggestion": ""}, headers=student)
    assert client.post(submit, json=payload, headers=student).json["success"]
    response = client.get("/api/student/questionnaires/my_registrations", headers=student).json["registrations"][0]
    rid = response["response_id"]
    assert response["registration_open"]
    template.status = "closed"
    database.session.commit()
    assert not client.put(f"/api/student/questionnaire/update/{rid}", json=payload, headers=student).json["success"]
    assert not client.post(f"/api/student/questionnaire/cancel/{rid}", headers=student).json["success"]
    template.status = "active"
    template.end_time = now - timedelta(seconds=1)
    database.session.commit()
    assert client.get("/api/admin/questionnaires/all", headers=admin).json["questionnaires"][0]["registration_state"] == "ended"
    assert not client.get(available, headers=student).json["questionnaires"]
    assert not client.put(f"/api/student/questionnaire/update/{rid}", json=payload, headers=student).json["success"]
