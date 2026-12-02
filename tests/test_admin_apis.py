"""Administration API and authorization regression tests."""

from xlsx_upload import downloaded, xlsx_file
from backend.models import Admin, Student
from backend.services.otp_service import has_totp
from backend.utils.passwords import client_password_digest


def test_student_list_and_otp_reset_for_system_admin(
    app, database, seed_legacy_payload, minimal_payload, login
):
    """学生列表对系统管理员附带联系方式与 OTP 状态；重置学生 OTP = 置为未绑定。"""
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    system = login("system", "adminpass", "admin")
    normal = login("admin", "adminpass", "admin")

    full = client.get("/api/admin/students", headers={"Authorization": system}).get_json()
    student_row = next(s for s in full["students"] if s["student_id"] == "1001")
    assert student_row["phone"] == "13800000000"
    assert "has_otp" in student_row

    # 普通管理员看不到联系方式
    limited = client.get("/api/admin/students", headers={"Authorization": normal}).get_json()
    assert all("phone" not in s for s in limited["students"])

    # 先让学生绑定 OTP（登录第一步自动绑定，邮件打桩）
    login("1001", "pass123", "student")
    bound = client.get("/api/admin/students", headers={"Authorization": system}).get_json()
    assert next(s for s in bound["students"] if s["student_id"] == "1001")["has_otp"] is True

    # 系统管理员重置学生 OTP：置为未绑定，不返回二维码、不发邮件
    reset = client.post(
        "/api/admin/students/reset_otp",
        json={"student_id": "1001"},
        headers={"Authorization": system},
    )
    payload = reset.get_json()
    assert payload["success"] is True
    assert "otp_qr" not in payload
    student = database.session.get(Student, "1001")
    database.session.refresh(student)
    assert not has_totp(student)

    # 普通管理员无权重置
    denied = client.post(
        "/api/admin/students/reset_otp",
        json={"student_id": "1001"},
        headers={"Authorization": normal},
    )
    assert denied.status_code == 403


def test_admin_otp_reset_takes_effect_only_after_confirm(
    app, database, seed_legacy_payload, minimal_payload, login
):
    """系统管理员重置管理员 OTP：弹窗展示候选二维码，二次确认后才写入。"""
    from backend.services.otp_service import get_totp_secret

    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    token = login("system", "adminpass", "admin")
    login("admin", "adminpass", "admin")  # 让 admin 先绑定 OTP
    admin = database.session.get(Admin, "admin")
    old_otp = get_totp_secret(admin)
    assert old_otp

    begin = client.post(
        "/api/admin/admins/reset_otp",
        json={"admin_id": "admin"},
        headers={"Authorization": token},
    )
    payload = begin.get_json()
    assert payload["success"] is True
    assert payload["ticket"] and payload["otp_qr"].startswith("data:image/png")
    database.session.refresh(admin)
    assert get_totp_secret(admin) == old_otp  # 确认前不变

    confirmed = client.post(
        "/api/admin/admins/reset_otp/confirm",
        json={"ticket": payload["ticket"]},
        headers={"Authorization": token},
    )
    assert confirmed.get_json()["success"] is True
    database.session.refresh(admin)
    assert get_totp_secret(admin) == payload["otp_secret"] != old_otp

    # 普通管理员无权发起
    normal = login("admin", "adminpass", "admin")
    assert (
        client.post(
            "/api/admin/admins/reset_otp",
            json={"admin_id": "admin"},
            headers={"Authorization": normal},
        ).status_code
        == 403
    )
    # system 账号只能走本机维护页
    builtin = client.post(
        "/api/admin/admins/reset_otp",
        json={"admin_id": "system"},
        headers={"Authorization": token},
    )
    assert builtin.get_json()["success"] is False


def test_system_admin_role_is_reserved_for_builtin_account(
    app, database, seed_legacy_payload, minimal_payload, login
):
    """系统管理员固定为内置 system 账号：接口不能创建或提升 system_admin。"""
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    token = login("system", "adminpass", "admin")

    created = client.post(
        "/api/admin/admins",
        json={"admin_id": "boss", "password": "x123456", "role": "system_admin"},
        headers={"Authorization": token},
    )
    assert created.get_json()["success"] is False

    promoted = client.put(
        "/api/admin/admins",
        json={"admin_id": "admin", "role": "system_admin"},
        headers={"Authorization": token},
    )
    assert promoted.get_json()["success"] is False


def test_batch_import_does_not_reset_existing_password(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    token = login("system", "adminpass", "admin")

    response = client.post(
        "/api/admin/students/batch",
        data={"file": xlsx_file(downloaded(client, "/api/admin/students/batch", {"Authorization":token})[0],
                               [["1001","改名学生","","","",""],["2002","新学生","","","",""]])},
        headers={"Authorization": token},
    )
    assert response.status_code == 200
    assert response.get_json()["added"] == 1
    assert response.get_json()["updated"] == 1

    old_login = client.post(
        "/api/auth/token",
        data={
            "username": "1001",
            "password": client_password_digest("pass123"),
            "user_type": "student",
        },
    )
    assert old_login.status_code == 200


def test_activity_permission_holes_are_closed(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    system_token = login("system", "adminpass", "admin")
    normal_token = login("admin", "adminpass", "admin")

    created = client.post(
        "/api/admin/activities",
        json={"name": "系统活动", "department": "团委"},
        headers={"Authorization": system_token},
    )
    assert created.status_code == 200
    activity_id = created.get_json()["activity_id"]

    denied_delete = client.delete(
        "/api/admin/activities",
        json={"activity_id": activity_id},
        headers={"Authorization": normal_token},
    )
    assert denied_delete.status_code == 403

    record = client.post(
        "/api/admin/records",
        json={"activity_id": activity_id, "record_name": "记录", "categories": ["思想品德"]},
        headers={"Authorization": system_token},
    )
    record_id = record.get_json()["record_id"]
    entry = client.post(
        "/api/admin/entries",
        json={"record_id": record_id, "student_id": "1001", "credits": 1, "categories": ["思想品德"]},
        headers={"Authorization": system_token},
    )
    assert entry.status_code == 200
    entry_id = entry.get_json()["entry_id"]

    denied_update = client.put(
        "/api/admin/entries",
        json={"record_id": record_id, "entry_id": entry_id, "credits": 2},
        headers={"Authorization": normal_token},
    )
    denied_delete_entry = client.delete(
        "/api/admin/entries",
        json={"record_id": record_id, "entry_id": entry_id},
        headers={"Authorization": normal_token},
    )
    assert denied_update.status_code == 403
    assert denied_delete_entry.status_code == 403

    allowed = client.put(
        "/api/admin/entries",
        json={"record_id": record_id, "entry_id": entry_id, "credits": 2},
        headers={"Authorization": system_token},
    )
    assert allowed.status_code == 200


def test_record_detail_and_batch_entry_flow(app, database, seed_legacy_payload, minimal_payload, login):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    token = login("admin", "adminpass", "admin")
    activities = client.get("/api/admin/activities", headers={"Authorization": token}).get_json()["activities"]
    activity_id = activities[0]["activity_id"]
    records = client.get(
        f"/api/admin/activities/{activity_id}/records", headers={"Authorization": token}
    ).get_json()["records"]
    record_id = records[0]["record_id"]

    url = f"/api/admin/records/{record_id}/batch/add"
    batch = client.post(
        url, data={"file":xlsx_file(downloaded(client,url,{"Authorization":token})[0], [
            ["测试学生二","1.5","文体活动"],["不存在姓名","1","文体活动"],["3001","2","文体活动"]])},
        headers={"Authorization": token},
    )
    assert batch.status_code == 200
    payload = batch.get_json()
    assert payload["added"] == 2
    assert payload["ignored"] == 1

    detail = client.get(f"/api/admin/records/{record_id}", headers={"Authorization": token})
    entries = detail.get_json()["record"]["entries"]
    assert any(item["student_id"] == "3001" for item in entries)
    assert all("entry_id" in item for item in entries)

    deleted = client.post(
        "/api/admin/entries/batch_delete",
        json={"record_id": record_id, "student_ids": ["3001"]},
        headers={"Authorization": token},
    )
    assert deleted.get_json()["deleted"] == 1


def test_record_level_categories_model(app, database, seed_legacy_payload, minimal_payload, login):
    """学分类别设在记录一级：活动类别=记录类别并集；条目类别 ⊆ 记录类别；缩减受冲突保护。"""
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    token = login("system", "adminpass", "admin")
    headers = {"Authorization": token}

    # 创建活动不再指定类别；类别挂在记录上
    activity_id = client.post(
        "/api/admin/activities", json={"name": "建模活动"}, headers=headers
    ).get_json()["activity_id"]

    no_categories = client.post(
        "/api/admin/records",
        json={"activity_id": activity_id, "record_name": "空记录"},
        headers=headers,
    )
    assert no_categories.get_json()["success"] is False

    r1 = client.post(
        "/api/admin/records",
        json={"activity_id": activity_id, "record_name": "记录一", "categories": ["思想品德"]},
        headers=headers,
    ).get_json()["record_id"]
    r2 = client.post(
        "/api/admin/records",
        json={"activity_id": activity_id, "record_name": "记录二", "categories": ["学业发展", "文体活动"]},
        headers=headers,
    ).get_json()["record_id"]

    # 活动类别 = 记录类别并集（去重、按声明顺序）
    activities = client.get("/api/admin/activities", headers=headers).get_json()["activities"]
    activity = next(a for a in activities if a["activity_id"] == activity_id)
    assert activity["categories"] == ["思想品德", "学业发展", "文体活动"]

    # 条目类别必须在记录类别范围内
    bad = client.post(
        "/api/admin/entries",
        json={"record_id": r1, "student_id": "1001", "credits": 1, "categories": ["文体活动"]},
        headers=headers,
    )
    assert bad.get_json()["success"] is False
    ok = client.post(
        "/api/admin/entries",
        json={"record_id": r1, "student_id": "1001", "credits": 1, "categories": ["思想品德"]},
        headers=headers,
    )
    assert ok.get_json()["success"] is True

    # 记录详情返回记录类别
    detail = client.get(f"/api/admin/records/{r1}", headers=headers).get_json()["record"]
    assert detail["categories"] == ["思想品德"]
    assert detail["activity_categories"] == ["思想品德", "学业发展", "文体活动"]

    # 缩减记录类别：仍有条目使用该类别时被拒绝；条目调整后可以缩减
    conflict = client.put(
        "/api/admin/records", json={"record_id": r1, "categories": ["学业发展"]}, headers=headers
    )
    assert conflict.get_json()["success"] is False
    assert "思想品德" in conflict.get_json()["message"]
    client.delete(
        "/api/admin/entries",
        json={"record_id": r1, "student_id": "1001"},
        headers=headers,
    )
    shrunk = client.put(
        "/api/admin/records", json={"record_id": r1, "categories": ["学业发展"]}, headers=headers
    )
    assert shrunk.get_json()["success"] is True
    activities = client.get("/api/admin/activities", headers=headers).get_json()["activities"]
    activity = next(a for a in activities if a["activity_id"] == activity_id)
    assert activity["categories"] == ["学业发展", "文体活动"]

    # 空记录 r2 改类别不受影响；删除记录后活动类别随之收缩
    client.delete("/api/admin/records", json={"record_id": r2}, headers=headers)
    activities = client.get("/api/admin/activities", headers=headers).get_json()["activities"]
    activity = next(a for a in activities if a["activity_id"] == activity_id)
    assert activity["categories"] == ["学业发展"]
