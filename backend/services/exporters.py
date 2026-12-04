"""Safe CSV/XLSX export helpers."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from flask import send_file
from backend.services.xlsx_times import EXCEL_FORMATS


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
    *,
    configure_sheet: Callable[[Worksheet], None] | None = None,
    template: bool = False,
):
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = re.sub(r"[\\/*?:\[\]]", "_", excel_value(sheet_title))[:31] or "数据"
    worksheet.freeze_panes = "A2"
    worksheet.row_dimensions[1].height = 32
    font = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="315879")
    alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrapped = Alignment(vertical="center", wrap_text=True)
    for col, label in enumerate(header, 1):
        cell = worksheet.cell(1, col, excel_value(label))
        cell.data_type = "s"
        cell.font, cell.fill, cell.alignment = font, fill, alignment
        dim = worksheet.column_dimensions[cell.column_letter]
        dim.width = min(60, max(16, len(str(label)) * 1.7 + 4))
        if label in {"场次志愿", "意向学分类别", "建议", "备注"}:
            dim.width = 36
        if label in {"报名时间", "提交时间", "签到时间", "更新时间"}:
            dim.number_format = EXCEL_FORMATS["timestamp"]
            dim.width = max(dim.width, 22)
        elif label in {"学号", "学号或姓名", "手机号"} or (template and label not in {"学分", "原学分", "新学分"}):
            dim.number_format = "@"
    for line, row in enumerate(rows, 2):
        for col, value in enumerate(row, 1):
            if value is None:
                continue
            cell = worksheet.cell(line, col, excel_value(value))
            if isinstance(value, str):
                cell.data_type = "s"
                cell.alignment = wrapped
            if template or header[col - 1] in {"报名时间", "提交时间", "签到时间", "更新时间", "学号", "手机号"}:
                cell.number_format = worksheet.column_dimensions[cell.column_letter].number_format
    worksheet.auto_filter.ref = f"A1:{get_column_letter(len(header))}{worksheet.max_row}"
    if configure_sheet:
        configure_sheet(worksheet)

    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=" ".join(excel_value(filename).splitlines()),
    )
