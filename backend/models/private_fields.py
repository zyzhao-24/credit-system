"""Encrypted enrollment fields with read compatibility for older SQLite rows."""

import json

from flask import current_app
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from backend.utils.crypto import decrypt_secret, encrypt_secret


class EnrollmentField(TypeDecorator):
    impl = Text
    cache_ok = True
    prefix = "enc:v1:"

    def __init__(self, structured=False):
        super().__init__()
        self.structured = structured

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return value
        plain = json.dumps(value, ensure_ascii=False) if self.structured else value
        return self.prefix + encrypt_secret(plain, current_app.config["SECRET_KEY"])

    def process_result_value(self, value, dialect):
        if value is None:
            return value
        if value.startswith(self.prefix):
            value = decrypt_secret(value[len(self.prefix):], current_app.config["SECRET_KEY"])
            if not value:
                raise ValueError("无法解密报名信息，请检查原有 SECRET_KEY")
        return json.loads(value) if self.structured else value
