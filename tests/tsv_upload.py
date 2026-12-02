import csv
from io import BytesIO, StringIO


def tsv_file(header, rows, encoding="utf-8-sig"):
    text = StringIO(newline="")
    writer = csv.writer(text, delimiter="\t")
    writer.writerow(header)
    writer.writerows(rows)
    return BytesIO(text.getvalue().encode(encoding)), "填写好的模板.tsv"


def downloaded(client, url, headers, selection=None):
    result = (client.post(url + "/template", headers=headers, json={"student_ids":selection})
              if selection else client.get(url + "/template", headers=headers))
    assert result.status_code == 200 and "tab-separated-values" in result.content_type
    return list(csv.reader(StringIO(result.data.decode("utf-8-sig"), newline=""), delimiter="\t"))


def post_registrations(client, url, *, headers, rows):
    header, = downloaded(client, url, headers)
    records = []
    for row in rows:
        values = {"学号":row["student_id"], "报名时间":row.get("submit_time","")}
        for rank, slot in enumerate(row.get("session_choices", []), 1):
            column = next(col for col in header if col.startswith("场次顺位：") and col.endswith(f"[{slot}]"))
            values[column] = rank
        records.append([values.get(col, "") for col in header])
    return client.post(url, headers=headers, data={"file":tsv_file(header, records)})
