from datetime import date, datetime, time, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900, to_excel

from backend.models import ActivityQuestionnaire, QuestionnaireResponse
from backend.services.questionnaires import questionnaire_now
from backend.services.xlsx_times import parse_xlsx_time


@pytest.mark.parametrize("epoch", [CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900])
def test_temporal_columns_round_trip(app, database, seed_legacy_payload, minimal_payload, login, epoch):
    seed_legacy_payload(minimal_payload)
    client = app.test_client()
    headers = {"Authorization": login("system", "adminpass", "admin")}
    modes = ["date", "month", "time", "datetime-local"]
    questions = [{"question_id": mode, "question_text": mode, "question_type": "datetime",
                  "datetime_mode": mode, "datetime_style": "chinese"} for mode in modes]
    now = questionnaire_now()
    template = ActivityQuestionnaire(questionnaire_id="times", title="时间格式", custom_questions=questions,
                                     start_time=now-timedelta(days=1), end_time=now+timedelta(days=1))
    database.session.add(template)
    database.session.commit()
    url = "/api/admin/questionnaire/times/registrations/batch"
    book = load_workbook(BytesIO(client.get(url + "/template", headers=headers).data))
    book.epoch = epoch
    sheet = book.active
    stamp = datetime(2025, 12, 5, 9, 30, 15)
    sheet.append(["1001", stamp, stamp, to_excel(stamp, epoch), time(9, 30), stamp])
    sheet["C2"].number_format = "m/d/yyyy"
    sheet["D2"].number_format = "General"  # plain numeric date serial, also valid
    sheet["F2"].number_format = "m/d/yyyy h:mm AM/PM"
    sheet.append(["1002", "2025-12-05T01:30:15Z", "2025-12-05", "2025/12", "9:30 AM", "2025/12/5 9:30"])
    upload = BytesIO()
    book.save(upload)
    book.close()
    upload.seek(0)
    assert client.post(url, headers=headers, data={"file":(upload,"登记.xlsx")}).json["success"]
    for row in QuestionnaireResponse.query.filter_by(questionnaire_id="times"):
        assert row.submit_time == stamp
        assert [row.custom_answers[m]["answer"] for m in modes] == [
            "2025年12月05日", "2025年12月", "09时30分", "2025年12月05日 09时30分"]

    # The original question definitions survive removal of the questions.
    template.custom_questions = []
    database.session.commit()
    export = client.get("/api/admin/questionnaire/responses/times/export", headers=headers)
    report = load_workbook(BytesIO(export.data))
    for cells in list(report.active.rows)[1:]:
        assert cells[6].value == stamp and '"T"' in cells[6].number_format
        assert [c.value for c in cells[-4:]] == ["2025-12-05", "2025-12", "09:30", "2025-12-05T09:30"]
    report.close()


@pytest.mark.parametrize(("value","mode"), [
    ("2026-02-29", "date"), ("2025/12/05 24:30", "datetime-local"),
    ("12/05/2026", "date"), ("2026-13", "month"), ("09:77", "time"),
])
def test_invalid_or_ambiguous_text_is_rejected(value, mode):
    with pytest.raises(ValueError):
        parse_xlsx_time(value, mode)


def test_excel_date_and_twelve_hour_clock():
    assert parse_xlsx_time("12/31/2025", "date").date() == date(2025, 12, 31)
    assert parse_xlsx_time("31/12/2025", "date").date() == date(2025, 12, 31)
    assert parse_xlsx_time("2025-12-05 9:30 PM", "datetime-local").hour == 21
