from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from backend.models import Activity, ActivityQuestionnaire, QuestionnaireResponse
from backend.services import checkin
from backend.services.questionnaires import questionnaire_now


@pytest.fixture(autouse=True)
def separate_login_ticket_bucket(monkeypatch):
    # Each synthetic installation has its own accounts and login budgets.
    monkeypatch.setattr("backend.api.auth._ticket_issues", {})


def setup_attendance(app, database, seed, payload, login):
    seed(payload)
    now = questionnaire_now()
    q = ActivityQuestionnaire(questionnaire_id="attendance", title="现场", activity_id="activity-1",
             sessions=[dict(id=s,name=s,time="",capacity=0,record_id="") for s in ("A","B")],
             start_time=now-timedelta(hours=2),end_time=now+timedelta(hours=2))
    database.session.add(q)
    database.session.flush()
    for sid in ("1001","1002"):
        database.session.add(QuestionnaireResponse(questionnaire_id="attendance",response_id=sid,student_id=sid,
            student_name="测试"+sid,submit_time=now,assigned_session="A",session_choices=["A"]))
    database.session.commit()
    return ({"Authorization":login("admin","adminpass","admin")},
            {"Authorization":login("1001","pass123","student")}, {"Authorization":login("1002","pass456","student")})


ADMIN = "/api/admin/questionnaire/attendance/checkin"
STUDENT = "/api/student/questionnaire/attendance/checkin"


def test_public_rotation_windows_and_rounds(app,database,seed_legacy_payload,minimal_payload,login,monkeypatch):
    staff, first, second = setup_attendance(app,database,seed_legacy_payload,minimal_payload,login)
    client=app.test_client()
    clock=[1000.0]
    monkeypatch.setattr(checkin,"server_time",lambda:clock[0])
    def toggle(action, slot="A", **extra):
        return client.post(f"{ADMIN}/{action}",headers=staff,json={"session":slot,**extra}).json
    def ticket(slot="A"):
        return client.get(f"{ADMIN}/public",headers=staff,query_string={"session":slot}).json
    def redeem(token, who=first):
        return client.post(STUDENT,headers=who,json={"token":token}).json

    assert toggle("open")["success"] and not ticket()["success"]
    assert toggle("public",enabled=True)["success"]
    t=ticket()["token"]
    assert checkin.PUBLIC_CODE.fullmatch(t) and len(t) == 17
    clock[0]=1000.9
    assert ticket()["token"]==t
    clock[0]=1001
    assert ticket()["token"]!=t
    assert toggle("open",slot="B")["success"] and toggle("public",slot="B",enabled=True)["success"]
    assert not redeem(ticket("B")["token"])["success"]
    short_url = "/api/student/checkin/public"
    assert not client.post(short_url, headers=first, json={"token":ticket("B")["token"]}).json["success"]
    assert not redeem("000000")["success"]
    clock[0]=1004.999
    one=redeem(t)
    two=client.post(short_url, headers=second, json={"token":t}).json
    assert one["checkin_method"]==two["checkin_method"]=="public"
    assert one["checkin_operator"]=="1001" and two["checkin_operator"]=="1002"
    assert redeem(t)["already_checked_in"]
    clock[0]=1005.0
    assert not redeem(t)["success"]
    assert not client.post(short_url, headers=first, json={"token":t}).json["success"]
    fresh=ticket()["token"]
    assert toggle("public",enabled=False)["success"] and not redeem(fresh)["success"]
    assert toggle("public",enabled=True)["success"] and not redeem(fresh)["success"]
    next_round=ticket()["token"]
    assert toggle("close")["success"] and not ticket()["success"]
    assert toggle("open")["success"] and toggle("public",enabled=True)["success"]
    assert not redeem(next_round)["success"] and ticket("B")["success"]


def test_personal_scope_cancel_and_simultaneous_methods(app,database,seed_legacy_payload,minimal_payload,login,monkeypatch):
    staff, first, _ = setup_attendance(app,database,seed_legacy_payload,minimal_payload,login)
    client=app.test_client()
    monkeypatch.setattr(checkin,"server_time",lambda:1000.25)
    for s in ("A","B"):
        assert client.post(ADMIN+"/open",headers=staff,json={"session":s}).json["success"]
    assert client.post(ADMIN+"/public",headers=staff,json={"session":"A","enabled":True}).json["success"]
    public=client.get(ADMIN+"/public?session=A",headers=staff).json["token"]
    personal=client.post(STUDENT+"/personal",headers=first).json["token"]
    assert checkin.PERSONAL_CODE.fullmatch(personal) and len(personal) <= 34
    scan={"session":"A","token":personal}
    assert not client.post(ADMIN+"/personal",headers=staff,json={
        **scan, "token":personal[:-1] + ("A" if personal[-1] != "A" else "B")
    }).json["success"]
    preview=client.post(ADMIN+"/personal",headers=staff,json=scan).json
    assert preview["student_id"]=="1001" and not preview["checked_in_at"]
    assert not client.post(ADMIN+"/personal",headers=staff,json={**scan,"session":"B","confirm":True}).json["success"]
    assert not client.post(STUDENT,headers=first,json={"token":personal}).json["success"]
    assert not client.post(ADMIN+"/personal",headers=staff,json={**scan,"token":public}).json["success"]
    manual="/api/admin/questionnaire/response/1001/checkin/confirm"
    assert not client.post(manual,headers=staff,json={"session":"B"}).json["success"]
    barrier=Barrier(3)
    def write(args):
        path, headers, body=args
        with app.test_client() as concurrent:
            barrier.wait(10)
            return concurrent.post(path,headers=headers,json=body).json
    with ThreadPoolExecutor(3) as executor:
        results=list(executor.map(write,[(STUDENT,first,{"token":public}),(ADMIN+"/personal",staff,{**scan,"confirm":True}),
                                         (manual,staff,{"session":"A"})]))
    assert all(r["success"] for r in results)
    assert client.post(ADMIN+"/personal",headers=staff,json={**scan,"confirm":True}).json["already_checked_in"]
    assert sum(not r["already_checked_in"] for r in results)==1
    assert len({(r["checked_in_at"],r["checkin_method"],r["checkin_operator"]) for r in results})==1
    assert client.post("/api/admin/questionnaire/response/1001/checkin/cancel",headers=staff).json["success"]
    assert not client.post(ADMIN+"/personal",headers=staff,json={**scan,"confirm":True}).json["success"]
    new=client.post(STUDENT+"/personal",headers=first).json["token"]
    assert new!=personal
    assert client.post(ADMIN+"/close",headers=staff,json={"session":"A"}).json["success"]
    assert client.post(ADMIN+"/open",headers=staff,json={"session":"A"}).json["success"]
    assert not client.post(ADMIN+"/personal",headers=staff,json={**scan,"token":new,"confirm":True}).json["success"]


def test_staff_access_follows_activity_permissions(app,database,seed_legacy_payload,minimal_payload,login):
    staff, student, _ = setup_attendance(app,database,seed_legacy_payload,minimal_payload,login)
    client = app.test_client()
    assert client.post(ADMIN+"/open",headers=staff,json={"session":"A"}).json["success"]
    assert client.post(ADMIN+"/public",headers=staff,json={"session":"A","enabled":True}).json["success"]
    token = client.post(STUDENT+"/personal",headers=student).json["token"]
    activity = database.session.get(Activity, "activity-1")
    activity.allowed_editors = []
    database.session.commit()
    assert client.get(ADMIN+"/public?session=A",headers=staff).status_code == 403
    for url, body in [(ADMIN+"/public", {"session":"A","enabled":False}),
                      (ADMIN+"/personal", {"session":"A","token":token,"confirm":True}),
                      ("/api/admin/questionnaire/response/1001/checkin/confirm", {"session":"A"})]:
        assert client.post(url,headers=staff,json=body).status_code == 403
    row = QuestionnaireResponse.query.filter_by(response_id="1001").one()
    assert row.checked_in_at is None


def test_upgrade_accepts_unexpired_old_codes(app, database, seed_legacy_payload, minimal_payload, login, monkeypatch):
    staff, student, _ = setup_attendance(app, database, seed_legacy_payload, minimal_payload, login)
    client = app.test_client()
    monkeypatch.setattr(checkin, "server_time", lambda: 1000.5)
    client.post(ADMIN+"/open", headers=staff, json={"session":"A"})
    client.post(ADMIN+"/public", headers=staff, json={"session":"A","enabled":True})
    client.post(STUDENT+"/personal", headers=student)
    template = database.session.get(ActivityQuestionnaire, "attendance")
    row = QuestionnaireResponse.query.filter_by(response_id="1001").one()
    generation = checkin.round_for(template, "A")
    old_public = checkin._serializer("public", "attendance").dumps(["A", generation["public"], 1000])
    old_personal = checkin._serializer("personal", "attendance").dumps(["A", generation["id"], "1001", row.checkin_code])
    assert client.post(ADMIN+"/personal", headers=staff, json={"session":"A","token":old_personal}).json["success"]
    assert client.post(STUDENT, headers=student, json={"token":old_public}).json["success"]
    monkeypatch.setattr(checkin, "server_time", lambda: 1005.0)
    assert not client.post(STUDENT, headers=student, json={"token":old_public}).json["success"]


def test_spa_permits_bundled_camera_decoder(app, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr("backend.FRONTEND_DIST", tmp_path)
    with app.test_client().get("/login") as response:
        assert response.status_code == 200 and response.mimetype == "text/html"
        policy = response.headers["Content-Security-Policy"]
    directives = [part.strip().split() for part in policy.split(";")]
    assert ["worker-src", "'self'", "blob:"] in directives
    assert ["script-src", "'self'"] in directives
