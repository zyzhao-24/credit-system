from datetime import timedelta

import pytest

from backend.models import ActivityQuestionnaire, Student
from backend.services.questionnaires import questionnaire_now
from xlsx_upload import post_registrations


@pytest.mark.parametrize("closure", ["deadline", "manual"])
def test_extension_restores_normal_allocation_except_checked_in_students(
    app, database, seed_legacy_payload, minimal_payload, login, closure
):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    admin = {"Authorization": login("system", "adminpass", "admin")}
    editor = {"Authorization": login("admin", "adminpass", "admin")}
    student = {"Authorization": login("1001", "pass123", "student")}
    now = questionnaire_now().replace(second=0, microsecond=0)
    original_end = now + timedelta(hours=1)
    fmt = "%Y-%m-%dT%H:%M"
    slots = [{"id":id_, "name":id_, "time":"2026-12-15T14:00", "record_id":"record-1", "capacity":cap}
             for id_,cap in [("A",2),("B",1)]]
    definition = {"activity_id":"activity-1", "title":"可延期报名", "start_time":(now-timedelta(days=2)).strftime(fmt),
                  "end_time":original_end.strftime(fmt), "sessions":slots, "custom_questions":[]}
    qid = client.post("/api/admin/questionnaire/create_template", headers=admin, json=definition).json["questionnaire_id"]
    template = database.session.get(ActivityQuestionnaire, qid)
    edit = f"/api/admin/questionnaire/template/{qid}"
    batch = f"/api/admin/questionnaire/{qid}/registrations/batch"

    def roster():
        rows = client.get(f"/api/admin/questionnaire/responses/{qid}",headers=admin).json["responses"]
        return {row["student_id"]:row for row in rows}

    def register_row(sid, choices, minutes):
        return {"student_id":sid, "session_choices":choices, "submit_time":(now-timedelta(minutes=minutes)).strftime(fmt)}

    # Leave an actual student account outside the initial roster so that it can
    # exercise the student submission endpoint after reopening.
    for sid in ("1003","1004"):
        database.session.add(Student(student_id=sid,name=sid,phone="13800000000",wechat="wx",password_hash="unused"))
    database.session.commit()
    assert post_registrations(client,batch,headers=admin,rows=[
        register_row("1002",["A","B"],50), register_row("1003",["A"],40)]).json["success"]
    initial = roster()
    checked_id = initial["1003"]["response_id"]
    assert client.post(f"/api/admin/questionnaire/{qid}/checkin/open",headers=admin,json={"session":"A"}).json["success"]
    signed = client.post(f"/api/admin/questionnaire/response/{checked_id}/checkin/confirm",
                         headers=admin,json={"session":"A"}).json
    assert signed["success"]

    def assert_checked_slot_is_locked():
        for patch in ({"name":"改名"},{"time":"2026-12-15T18:00"},{"record_id":""},{"capacity":3}):
            changed_slots = [{**slots[0],**patch}, slots[1]]
            result = client.put(edit, headers=editor, json={"sessions":changed_slots}).json
            assert not result["success"] and "签到" in result["message"]

    assert_checked_slot_is_locked()
    extension = now + timedelta(hours=2)
    assert client.put(edit,headers=admin,json={"end_time":extension.strftime(fmt)}).json["version"] == 1
    if closure == "manual":
        # Production data may still have both obsolete flags. Neither gates dates.
        template.status = "closed"
        template.sessions_locked = True
        database.session.commit()
    assert client.put(edit, headers=admin, json={"end_time": (now-timedelta(minutes=1)).strftime(fmt)}).json["success"]
    assert_checked_slot_is_locked()
    view = next(q for q in client.get("/api/admin/questionnaires/all",headers=admin).json["questionnaires"] if q["questionnaire_id"] == qid)
    reopened = client.put(edit,headers=admin,json={
        "end_time":(extension+timedelta(hours=1)).strftime(fmt), "sessions":view["sessions"]}).json
    assert reopened["success"] and reopened["version"] == 1
    assert template.end_time == extension + timedelta(hours=1)
    assert_checked_slot_is_locked()
    assert initial["1002"]["assigned_session_id"] == roster()["1002"]["assigned_session_id"] == "A"
    assert qid in [q["questionnaire_id"] for q in client.get("/api/student/questionnaires/available",headers=student).json["questionnaires"]]
    assert client.post("/api/student/questionnaire/submit",headers=student,json={
        "questionnaire_id":qid,"session_choices":["B"]}).json["is_selected"]
    assert roster()["1001"]["assigned_session_id"] == "B"

    # A backdated admission now takes the last seat in A: the unchecked A
    # student moves to B and the later B applicant becomes waitlisted.
    assert post_registrations(client,batch,headers=admin,rows=[register_row("1004",["A"],60)]).json["success"]
    final = roster()
    assert final["1004"]["assigned_session_id"] == "A" and final["1002"]["assigned_session_id"] == "B"
    assert final["1003"]["assigned_session_id"] == "A" and final["1003"]["checked_in_at"] == signed["checked_in_at"]
    assert final["1001"]["is_waitlist"] and not final["1001"]["allocation_failed"]
    listed = next(q for q in client.get("/api/admin/questionnaires/all",headers=admin).json["questionnaires"] if q["questionnaire_id"] == qid)
    assert listed["checked_in_slot_ids"] == ["A"] and listed["registration_state"] == "open"

    # The other slot can change capacity and immediately take the waitlisted student.
    assert client.put(edit,headers=admin,json={"sessions":[slots[0],{**slots[1],"capacity":2}]}).json["success"]
    assert roster()["1001"]["assigned_session_id"] == "B"
    assert client.put(edit, headers=admin, json={"sessions":[{**slots[0], "name":"管理员改名","capacity":1},slots[1]]}).json["success"]
    assert roster()["1003"]["checked_in_at"] == signed["checked_in_at"]
    assert not client.delete("/api/admin/records",headers=admin,json={"record_id":"record-1"}).json["success"]
    assert client.put(edit, headers=admin, json={"sessions":[slots[1]]}).json["success"]
    receipt = roster()["1003"]
    assert receipt["assigned_session_id"] == "A" and receipt["checked_in_at"] == signed["checked_in_at"]
    assert client.post(f"/api/admin/questionnaire/response/{checked_id}/checkin/cancel",headers=admin).json["success"]
    assert client.put(edit,headers=admin,json={"sessions":[{**slots[0],"name":"新名称"},slots[1]]}).json["success"]
