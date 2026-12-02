from io import BytesIO
from openpyxl import Workbook, load_workbook


def xlsx_file(header, rows):
    book = Workbook()
    sheet = book.active
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()
    stream.seek(0)
    return stream, "填写好的模板.xlsx"


def downloaded(client, url, headers, selection=None):
    result = (client.post(url + "/template", headers=headers, json={"student_ids":selection})
              if selection else client.get(url + "/template", headers=headers))
    assert result.status_code == 200 and "spreadsheetml.sheet" in result.content_type
    book = load_workbook(BytesIO(result.data))
    try:
        return [list(row) for row in book.active.values]
    finally:
        book.close()


def post_registrations(client, url, *, headers, rows):
    header, = downloaded(client, url, headers)
    records = []
    for row in rows:
        values = {"学号":row["student_id"], "报名时间":row.get("submit_time","")}
        for rank, slot in enumerate(row.get("session_choices", []), 1):
            column = next(col for col in header if col.startswith("场次顺位：") and col.endswith(f"[{slot}]"))
            values[column] = rank
        records.append([values.get(col, "") for col in header])
    return client.post(url, headers=headers, data={"file":xlsx_file(header, records)})
