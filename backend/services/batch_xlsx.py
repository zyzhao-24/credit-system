"""Native Excel import templates with exact header validation."""

from datetime import date, datetime, time
from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from flask import request, send_file

from backend.services.exporters import excel_value

STUDENT_HEADER = ("学号", "姓名", "密码", "手机号", "微信号", "建议")
ENTRY_HEADERS = {
    "add": ("学号或姓名", "学分", "类别"),
    "checkin": ("学号", "姓名", "学分", "类别"),
    "update": ("条目ID", "学号", "姓名", "原学分", "原类别", "新学分", "新类别"),
}
MAX_UPLOAD = 5 * 1024 * 1024


def template_file(name, headers, rows=()):
    book = Workbook()
    sheet = book.active
    sheet.title = "录入数据"
    sheet.freeze_panes = "A2"
    sheet.append([excel_value(label) for label in headers])
    for idx, label in enumerate(headers, 1):
        dim = sheet.column_dimensions[get_column_letter(idx)]
        dim.width = min(60, max(16, len(label) * 1.7 + 4))
        dim.number_format = ("yyyy-mm-dd hh:mm" if label == "报名时间" else
                             "General" if label in {"学分", "原学分", "新学分"} else "@")
        cell = sheet.cell(1, idx)
        cell.data_type = "s"
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="315879")
    for row_number, row in enumerate(rows, 2):
        for column, value in enumerate(row, 1):
            if value is None:
                continue
            cell = sheet.cell(row_number, column, excel_value(value))
            if isinstance(value, str):
                cell.data_type = "s"
            cell.number_format = sheet.column_dimensions[cell.column_letter].number_format
    stream = BytesIO()
    book.save(stream)
    book.close()
    stream.seek(0)
    filename = " ".join(excel_value(name).splitlines()).replace("/", "_").replace(chr(92), "_") + ".xlsx"
    return send_file(stream, as_attachment=True, download_name=filename,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _compare_header(expected, actual):
    expected = [excel_value(label) for label in expected]
    for i in range(max(len(expected), len(actual))):
        if i >= len(expected):
            raise ValueError(f"表头不一致：多出第 {i + 1} 列，请使用原模板")
        if i >= len(actual) or not actual[i]:
            raise ValueError(f"表头不一致：第 {i + 1} 列缺少「{expected[i]}」")
        if actual[i] != expected[i]:
            raise ValueError(f"表头不一致：第 {i + 1} 列应为「{expected[i]}」，请保留原列名、顺序和空格")


def read_rows(headers, *, limit=10000, date_formats=None):
    if request.content_length and request.content_length > MAX_UPLOAD + 65536:
        raise ValueError("文件超过 5 MB，请拆分上传")
    upload = request.files.get("file")
    if not upload or not (upload.filename or "").lower().endswith(".xlsx"):
        raise ValueError("请上传填好的 .xlsx 模板")
    raw = upload.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("文件超过 5 MB，请拆分上传")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(info.file_size for info in archive.infolist()) > 32 * 1024 * 1024:
                raise ValueError("解压后的工作簿过大，请拆分上传")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            source = sheet.iter_rows()
            _compare_header(headers, [c.value for c in next(source, ())])
            rows = []
            for line, cells in enumerate(source, 2):
                if not any(c.value is not None for c in cells):
                    continue
                if len(rows) >= limit:
                    raise ValueError(f"每批最多 {limit} 条数据")
                if any(c.value is not None for c in cells[len(headers):]):
                    raise ValueError(f"第 {line} 行超出表头列数")
                values = {}
                for label, cell in zip(headers, cells):
                    value = cell.value
                    if value is None:
                        continue
                    if cell.data_type in {"e", "f"}:
                        raise ValueError(f"第 {line} 行「{label}」含公式或错误值，请粘贴为值")
                    if isinstance(value, (datetime, date, time)):
                        fmt = (date_formats or {}).get(label)
                        value = value.strftime(fmt) if fmt else value.isoformat()
                    elif label in {"学号", "学号或姓名"} and isinstance(value, (float, int)):
                        if len(str(int(value))) > 15:
                            raise ValueError(f"第 {line} 行学号过长，请用文本格式填写")
                        fmt = cell.number_format or ""
                        if isinstance(value, int) and fmt and len(fmt) <= 32 and set(fmt) == {"0"}:
                            value = str(value).zfill(len(fmt))
                    if str(value).strip():
                        values[label] = str(value).strip()
                if values:
                    rows.append((line, values))
            if not rows:
                raise ValueError("模板中没有填写数据")
            return rows
        finally:
            book.close()
    except (BadZipFile, InvalidFileException, KeyError, IndexError, OSError, ParseError, SyntaxError, EOFError) as exc:
        raise ValueError("无法读取 XLSX 工作簿，请使用下载的模板") from exc


def list_value(value, options=()):
    if not value:
        return []
    if value in options:
        return [value]
    separator = "\n" if "\n" in value else "、"
    return [s.strip() for s in value.split(separator) if s.strip()]
