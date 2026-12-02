from datetime import timedelta

from backend.models import ActivityQuestionnaire, Student
from backend.services.questionnaires import questionnaire_now
from xlsx_upload import post_registrations


def test_capacity_reasons_and_deadline(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    first = {"Authorization": login("1001", "pass123", "student")}
    second = {"Authorization": login("1002", "pass456", "student")}
    admin = {"Authorization": login("system", "adminpass", "admin")}
    now = questionnaire_now()
    database.session.add(Student(student_id="1003", name="三", phone="13800000000", wechat="wx", password_hash="unused"))
    database.session.commit()

    def submit(qid, headers, choices):
        result = client.post("/api/student/questionnaire/submit", headers=headers,
                             json={"questionnaire_id":qid, "session_choices":choices}).json
        assert result["success"]
        return result

    def mine(qid):
        regs = client.get("/api/student/questionnaires/my_registrations", headers=second).json["registrations"]
        return next(r for r in regs if r["questionnaire_id"] == qid)

    for qid, total, cap, prefs, reasons in [
        ("total", 1, 0, ["B"], ["total_full"]),
        ("slot", 2, 1, ["A"], ["choices_full"]),
        ("both", 1, 1, ["A"], ["total_full", "choices_full"]),
        ("total_unlimited", 0, 1, ["A"], ["choices_full"]),
        ("second_choice", 2, 1, ["A", "B"], []),
        ("all_unlimited", 0, 0, ["A"], []),
    ]:
        q = ActivityQuestionnaire(questionnaire_id=qid, title=qid, start_time=now-timedelta(days=1),
                                  end_time=now+timedelta(days=1), max_participants=total,
                                  sessions=[{"id":s,"name":s,"time":"","record_id":"","capacity":k} for s,k in [("A",cap),("B",0)]])
        database.session.add(q)
        database.session.commit()
        submit(qid, first, ["A"])
        result = submit(qid, second, prefs)
        available = client.get("/api/student/questionnaires/available",headers=second).json["questionnaires"]
        card = next(item for item in available if item["questionnaire_id"] == qid)
        for view in (result, card, mine(qid)):
            assert view["is_waitlist"] == bool(reasons) and not view["allocation_failed"]
            assert view["allocation_reasons"] == reasons
            assert view["assigned_count"] == (1 if reasons else 2)
            assert sum(s["assigned"] for s in view["sessions"]) == view["assigned_count"]
        assert card["response_count"] == 2
        if qid == "second_choice":
            assert result["assigned_session_id"] == "B"
        if qid == "slot":
            # Later B admission fills the total. At the second student's turn
            # only A was full, so the earlier explanation must not change.
            post = post_registrations(client, f"/api/admin/questionnaire/{qid}/registrations/batch", headers=admin,
                                      rows=[{"student_id":"1003","session_choices":["B"]}])
            assert post.json["success"]
            assert mine(qid)["assigned_count"] == 2
            assert mine(qid)["allocation_reasons"] == ["choices_full"]
        if qid == "both":
            q.status = "closed"
        else:
            q.end_time = now-timedelta(seconds=1)
        database.session.commit()
        final = mine(qid)
        assert final["allocation_failed"] == bool(reasons) and not final["is_waitlist"]
        assert final["allocation_reasons"] == (["total_full", "choices_full"] if qid == "slot" else reasons)
        if reasons:
            rid = next(r["response_id"] for r in client.get(
                f"/api/admin/questionnaire/responses/{qid}", headers=admin).json["responses"] if r["student_id"] == "1001")
            assert client.delete(f"/api/admin/questionnaire/response/{rid}", headers=admin).json["success"]
            promoted = mine(qid)
            assert promoted["is_selected"] and not promoted["allocation_failed"]
            assert not promoted["allocation_reasons"]
