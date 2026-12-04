"""Student administration API."""

from __future__ import annotations

import secrets
from backend.services.questionnaires import questionnaire_now

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from backend.auth.decorators import require_admin, require_system_admin
from backend.extensions import db
from backend.models import Student
from backend.services.batch_xlsx import STUDENT_HEADER, read_rows, template_file
from backend.services.exporters import xlsx_file_response
from backend.services.legacy_import import DATETIME_FORMAT
from backend.services.otp_service import clear_totp, has_totp, revoke_trusted_devices
from backend.services.ranking import format_datetime
from backend.services.students import PHONE_PATTERN, create_student, delete_student_account
from backend.utils.passwords import client_password_digest, hash_password_digest


admin_students_bp = Blueprint("admin_students", __name__)


def _error(message: str, status: int = 200, **extra):
    return jsonify({"success": False, "message": message, **extra}), status


def _apply_password(student: Student, password: str | None = None, password_hash: str | None = None) -> None:
    digest = password_hash or client_password_digest(password or "")
    _replace_password_hash(student, hash_password_digest(digest))


def _replace_password_hash(student: Student, stored_hash: str) -> None:
    student.password_hash = stored_hash
    student.password_reset_required = False
    # 管理员重置密码后：该学生旧令牌与"免 OTP"信任记录全部失效
    student.token_version = (student.token_version or 0) + 1
    revoke_trusted_devices(student)


@admin_students_bp.route("/api/admin/students", methods=["GET", "POST", "PUT", "DELETE"])
@require_admin
def manage_students():
    identity = g.current_identity
    is_system_admin = identity.get("role") == "system_admin"

    if request.method == "GET":
        # 联系方式、报名详情与 OTP 状态属于敏感信息，仅系统管理员可见
        students = [
            {
                "student_id": student.student_id,
                "name": student.name,
                **(
                    {
                        "phone": student.phone,
                        "wechat": student.wechat,
                        "suggestion": student.suggestion,
                        "updated_at": student.info_updated_at.strftime(DATETIME_FORMAT)
                        if student.info_updated_at
                        else "",
                        "has_otp": has_totp(student),
                    }
                    if is_system_admin
                    else {}
                ),
            }
            for student in Student.query.order_by(Student.student_id.asc()).all()
        ]
        return jsonify({"success": True, "students": students, "can_edit": is_system_admin})

    if not is_system_admin:
        return _error("仅系统管理员可以管理学生", 403)

    data = request.get_json(silent=True) or {}
    if request.method == "POST":
        student_id = data.get("student_id", "").strip()
        name = data.get("name", "").strip()
        password = data.get("password", "").strip()
        password_digest = data.get("password_hash", "").strip().lower()

        if not student_id.isdigit():
            return _error("学号只能包含数字")
        if not name:
            return _error("姓名不能为空")
        if db.session.get(Student, student_id):
            return _error("学号已存在")

        # 未指定密码时生成随机初始密码（仅本次响应可见），并要求首次登录改密
        initial_password = ""
        if not password and not password_digest:
            password = secrets.token_urlsafe(9)
            initial_password = password

        try:
            student = create_student(
                student_id,
                name,
                password_digest or password,
                password_is_digest=bool(password_digest),
            )
            if initial_password:
                student.password_reset_required = True
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        message = "已添加学生"
        if initial_password:
            message = "已添加学生，初始密码仅显示一次"
        return jsonify(
            {"success": True, "message": message, "initial_password": initial_password}
        )

    if request.method == "PUT":
        student_id = data.get("student_id", "")
        student = db.session.get(Student, student_id)
        if student is None:
            return _error("学生不存在")
        if "name" in data:
            name = str(data["name"] or "").strip()
            if not name:
                return _error("姓名不能为空")
            student.name = name
        if "password_hash" in data or "password" in data:
            if not data.get("password") and not data.get("password_hash"):
                return _error("密码不能为空")
            _apply_password(student, data.get("password"), data.get("password_hash"))
        db.session.commit()
        return jsonify({"success": True})

    student_id = data.get("student_id", "")
    student = db.session.get(Student, student_id)
    if student is None:
        return _error("学生不存在")
    deleted_responses = delete_student_account(student)
    db.session.commit()
    return jsonify(
        {"success": True, "message": f"已删除学生及其{deleted_responses}条报名记录"}
    )


@admin_students_bp.get("/api/admin/students/batch/template")
@require_system_admin
def student_import_template():
    return template_file("学生建档与更新模板", STUDENT_HEADER)


@admin_students_bp.post("/api/admin/students/batch")
@require_system_admin
def batch_students():
    if request.content_length and request.content_length > 5 * 1024 * 1024:
        return _error("文件过大，请拆分为 5 MB 以内的文件", 413)
    added = 0
    updated = 0
    errors: list[str] = []
    # 未填第三列密码的新学生：每人一个随机初始密码，仅本次响应可见
    generated_passwords: list[dict[str, str]] = []

    try:
        planned = []
        seen = set()
        for line_number, values in read_rows(STUDENT_HEADER):
            fields = {key: values[label] for key, label in zip(
                ("student_id", "name", "password", "phone", "wechat", "suggestion"), STUDENT_HEADER) if label in values}
            error = ""
            student_id = fields.get("student_id", "")
            if not error and (not student_id.isascii() or not student_id.isdigit() or len(student_id) > 32):
                error = "请提供有效学号（保留前导零）"
            if not error and fields.get("phone") and not PHONE_PATTERN.fullmatch(fields["phone"]):
                error = "手机号格式不正确"
            if not error and student_id in seen:
                error = "本批次学号重复，请将同一学生的信息放在一行"
            if error:
                errors.append(f"第{line_number}行：{error}")
                continue
            seen.add(student_id)
            planned.append((line_number, fields))

        # PBKDF2 for a whole class can take seconds. Finish hashing before
        # obtaining SQLite's single writer lock.
        known = {row.student_id for row in db.session.query(Student.student_id)}
        prepared = []
        for line_number, fields in planned:
            student_id = fields["student_id"]
            password = fields.get("password", "")
            initial = ""
            if student_id not in known:
                if not fields.get("name"):
                    errors.append(f"第{line_number}行：新学生需要姓名")
                    continue
                known.add(student_id)
                if not password:
                    initial = secrets.token_urlsafe(9)
            stored_hash = hash_password_digest(client_password_digest(password or initial)) if password or initial else ""
            prepared.append((line_number, fields, initial, stored_hash))

        for line_number, fields, initial, stored_hash in prepared:
            student_id = fields["student_id"]
            name = fields.get("name", "")
            student = db.session.get(Student, student_id)
            if student is None:
                if not name or not stored_hash:
                    errors.append(f"第{line_number}行：新学生需要姓名")
                    continue
                student = Student(student_id=student_id, name=name, password_hash=stored_hash,
                                  password_reset_required=bool(initial))
                db.session.add(student)
                db.session.flush()
                if initial:
                    generated_passwords.append({"student_id": student_id, "name": name, "password": initial})
                added += 1
            else:
                if name:
                    student.name = name
                if fields.get("password"):
                    _replace_password_hash(student, stored_hash)
                updated += 1
            for field in ("phone", "wechat", "suggestion"):
                if field in fields:
                    setattr(student, field, fields[field])
                    student.info_updated_at = questionnaire_now()
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return _error(str(exc), 400)
    except IntegrityError:
        db.session.rollback()
        return _error("学生资料已被其他操作修改，请刷新后重新导入", 409)

    return jsonify(
        {
            "success": bool(added or updated),
            "added": added,
            "updated": updated,
            "errors": errors,
            "outcome": "partial" if errors and (added or updated) else "rejected" if errors else "complete",
            "message": f"新增 {added}，更新 {updated}，跳过 {len(errors)} 行" + ("；请只修正并重传错误行" if errors else ""),
            "generated_passwords": generated_passwords,
        }
    )


@admin_students_bp.post("/api/admin/change_student_password")
@require_system_admin
def change_student_password():
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id", "")
    new_password = data.get("new_password", "")
    student = db.session.get(Student, student_id)
    if student is None:
        return _error("学生不存在")
    if not new_password:
        return _error("新密码不能为空")
    _apply_password(student, new_password)
    db.session.commit()
    return jsonify({"success": True, "message": "密码修改成功"})


# ========== 学生报名信息（原注册问卷，已并入 students 表） ==========
# 列表数据由 GET /api/admin/students 附带（仅系统管理员），这里保留编辑与导出。


@admin_students_bp.put("/api/admin/students/info")
@require_system_admin
def update_student_info():
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id", "").strip()
    phone = data.get("phone", "").strip()
    wechat = data.get("wechat", "").strip()
    suggestion = data.get("suggestion", "").strip()
    if phone and not PHONE_PATTERN.fullmatch(phone):
        return _error("手机号格式不正确")

    student = db.session.get(Student, student_id)
    if student is None:
        return _error("学生不存在")
    student.phone = phone
    student.wechat = wechat
    student.suggestion = suggestion
    student.info_updated_at = questionnaire_now()
    db.session.commit()
    return jsonify({"success": True, "message": "更新成功"})


@admin_students_bp.get("/api/admin/students/info/export")
@require_system_admin
def export_student_infos():
    rows = (
        (
            student.student_id,
            student.name,
            student.phone,
            student.wechat,
            student.suggestion,
            format_datetime(student.info_updated_at),
        )
        for student in Student.query.order_by(Student.student_id.asc()).all()
    )
    filename = f"学生报名信息_{questionnaire_now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return xlsx_file_response(
        filename, "学生报名信息", ["学号", "姓名", "手机号", "微信号", "建议", "更新时间"], rows
    )


@admin_students_bp.post("/api/admin/students/reset_otp")
@require_system_admin
def reset_student_otp():
    """将学生的 OTP 置为未绑定状态（立即生效，不发邮件、不生成新密钥）。

    学生下次登录时密码通过后，系统会自动重新生成 OTP 并把二维码发到其邮箱。
    """
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id", "").strip()
    student = db.session.get(Student, student_id)
    if student is None:
        return _error("学生不存在")
    clear_totp(student)
    db.session.commit()
    return jsonify(
        {
            "success": True,
            "message": "已将该学生的动态验证码置为未绑定，其下次登录时会自动通过邮箱重新绑定",
        }
    )
