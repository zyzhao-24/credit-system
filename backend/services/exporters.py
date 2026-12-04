"""Safe CSV/XLSX export helpers."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font

from flask import send_file


FORMULA_PREFIXES = ("=", "+", "-", "@")


# XML 1.0 text that can be serialized in an XLSX worksheet.
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def excel_value(value: Any):
    return _INVALID_XML.sub("", value)[:32767] if isinstance(value, str) else value


def safe_csv_value(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_PREFIXES):
        return f"'{text}"
    return text


def csv_file_response(filename: str, header: Sequence[Any], rows: Iterable[Sequence[Any]]):
    text_output = io.StringIO(newline="")
    writer = csv.writer(text_output)
    writer.writerow([safe_csv_value(value) for value in header])
    for row in rows:
        writer.writerow([safe_csv_value(value) for value in row])

    output = io.BytesIO(text_output.getvalue().encode("utf-8-sig"))
    output.seek(0)
    return send_file(
        output,
        mimetype="text/csv; charset=utf-8",
        as_attachment=True,
        download_name=" ".join(excel_value(filename).splitlines()),
    )


def xlsx_file_response(
    filename: str,
    sheet_title: str,
    header: Sequence[Any],
    rows: Iterable[Sequence[Any]],
):
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = re.sub(r"[\\/*?:\[\]]", "_", excel_value(sheet_title))[:31] or "数据"
    # None 写空串；数字保持数字类型（导出列可排序），字符串原样写入
    worksheet.append(["" if value is None else excel_value(value) for value in header])
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")
    for row in rows:
        worksheet.append(["" if value is None else excel_value(value) for value in row])

    # 公式注入中和：openpyxl 默认把以 = 开头的字符串写成公式单元格（quotePrefix
    # 不足以阻止，实测仍写入 <f>）；把这类单元格强制改回字符串类型，
    # Excel 中原样显示 "=..." 文本且不会执行（学生自填内容可能携带
    # WEBSERVICE/DDE 等载荷）
    for sheet_row in worksheet.iter_rows():
        for cell in sheet_row:
            if (
                isinstance(cell.value, str)
                and cell.value.startswith(FORMULA_PREFIXES)
            ):
                cell.data_type = "s"

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=" ".join(excel_value(filename).splitlines()),
    )
