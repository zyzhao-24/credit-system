"""Explicit, transactional conversion of legacy enrollment fields."""

import click
from flask.cli import with_appcontext
from sqlalchemy import Text, cast, select, update

from backend.extensions import db
from backend.models import ActivityQuestionnaire, QuestionnaireResponse, Student
from backend.models.private_fields import EnrollmentField


@click.command("encrypt-enrollment")
@click.option("--apply", is_flag=True, help="Encrypt existing values in one transaction.")
@with_appcontext
def encrypt_enrollment(apply):
    """Count legacy plaintext fields; pass --apply to convert them."""
    count = 0
    for model in (Student, ActivityQuestionnaire, QuestionnaireResponse):
        table = model.__table__
        pk, = table.primary_key.columns
        for column in table.columns:
            if not isinstance(column.type, EnrollmentField):
                continue
            raw = cast(column, Text)
            query = select(pk, raw).where(raw != "")
            for key, stored in db.session.execute(query):
                value = column.type.process_result_value(stored, db.engine.dialect)
                if stored.startswith(EnrollmentField.prefix):
                    continue
                count += 1
                if apply:
                    changed = db.session.execute(
                        update(table).where(pk == key, raw == stored).values({column: value})
                    )
                    if changed.rowcount != 1:
                        raise click.ClickException("数据已变动，请停写后重试；本次事务已取消")
    if apply:
        db.session.commit()
    click.echo(f"{'已加密' if apply else '待加密'}字段数：{count}")
