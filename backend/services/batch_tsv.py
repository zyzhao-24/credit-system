"""UTF-8 TSV templates. Header cells are compared verbatim before any data rows."""

import csv
from io import BytesIO, StringIO

from flask import request, send_file

STUDENT_HEADER = ("学号", "姓名", "密码", "手机号", "微信号", "建议")
ENTRY_HEADERS = {
    "add": ("学号或姓名", "学分", "类别"),
    "checkin": ("学号", "姓名", "学分", "类别"),
    "update": ("条目ID", "学号", "姓名", "原学分", "原类别", "新学分", "新类别"),
}
MAX_UPLOAD = 5 * 1024 * 1024


def spreadsheet_text(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def template_file(name, headers, rows=()):
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter="\t", lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([spreadsheet_text(value) for value in row])
    return send_file(BytesIO(output.getvalue().encode("utf-8-sig")), as_attachment=True,
                     download_name=" ".join(name.splitlines()).replace("/", "_").replace(chr(92), "_") + ".tsv", mimetype="text/tab-separated-values; charset=utf-8")


def _compare_header(expected, actual):
    for i in range(max(len(expected), len(actual))):
        if i >= len(expected):
            raise ValueError(f"表头不一致：多出第 {i + 1} 列，请使用原模板")
        if i >= len(actual) or not actual[i]:
            raise ValueError(f"表头不一致：第 {i + 1} 列缺少「{expected[i]}」")
        if actual[i] != expected[i]:
            raise ValueError(f"表头不一致：第 {i + 1} 列应为「{expected[i]}」，请保留原列名、顺序和空格")


def read_rows(headers, *, limit=10000):
    if request.content_length and request.content_length > MAX_UPLOAD + 65536:
        raise ValueError("文件超过 5 MB，请拆分上传")
    upload = request.files.get("file")
    if not upload or not (upload.filename or "").lower().endswith(".tsv"):
        raise ValueError("请上传填好的 .tsv 模板")
    raw = upload.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("文件超过 5 MB，请拆分上传")
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError("无法读取文件编码，请保存为 UTF-8 TSV") from exc
    if "\x00" in text:
        raise ValueError("无效的 TSV 文件，请保存为 UTF-8 TSV")
    reader = csv.reader(StringIO(text, newline=""), delimiter="\t", strict=True)
    try:
        _compare_header(headers, next(reader, []))
        rows = []
        for row in reader:
            if not any(value.strip() for value in row):
                continue
            if len(rows) >= limit:
                raise ValueError(f"每批最多 {limit} 条数据")
            if len(row) > len(headers):
                raise ValueError(f"第 {reader.line_num} 行超出表头列数（应为 {len(headers)} 列）")
            rows.append((reader.line_num, {key: value.strip() for key, value in zip(headers, row) if value.strip()}))
        if not rows:
            raise ValueError("模板中没有填写数据")
        return rows
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行 TSV 格式错误，请检查引号和制表符") from exc


def list_value(value, options=()):
    if not value:
        return []
    if value in options:
        return [value]
    separator = "\n" if "\n" in value else "、"
    return [s.strip() for s in value.split(separator) if s.strip()]
