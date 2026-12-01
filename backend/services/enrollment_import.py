"""Read questionnaire exports and the original headerless student list."""

import csv
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


COLUMNS = {
    "学号": "student_id", "您的学号": "student_id", "姓名": "name", "您的姓名": "name",
    "密码": "password", "初始密码": "password", "手机号": "phone", "手机号码": "phone",
    "您的手机号码": "phone", "微信号": "wechat", "您的微信号": "wechat", "建议": "suggestion",
    "您对今年的初级团校活动有什么建议呢？": "suggestion",
}


def read_enrollment_rows(text, upload):
    if upload and (upload.filename or "").lower().endswith(".xlsx"):
        source = BytesIO(upload.read())
        try:
            with ZipFile(source) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 32 * 1024 * 1024:
                    raise ValueError("解压后的工作簿过大，请拆分导入")
            book = load_workbook(source, read_only=True, data_only=True)
            try:
                sheet = book.worksheets[0]
                if (sheet.max_column or 0) > 256 or (sheet.max_row or 0) > 10000:
                    raise ValueError("每批最多支持 10000 行、256 列")
                rows = list(sheet.values)
            finally:
                book.close()
        except (BadZipFile, InvalidFileException, ParseError, KeyError, IndexError, OSError) as exc:
            raise ValueError("无法读取工作簿，请使用有效的 XLSX 文件") from exc
    else:
        if upload:
            text = upload.read().decode("utf-8-sig")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请粘贴学生数据或选择文件")
        text = text.lstrip("\ufeff")
        delimiter = "\t" if "\t" in text.splitlines()[0] else ","
        rows = list(csv.reader(StringIO(text), delimiter=delimiter, strict=True))
    if not rows:
        raise ValueError("文件为空")
    header = [COLUMNS.get(str(value).strip()) for value in rows[0]]
    labeled = "student_id" in header
    if labeled:
        fields = [field for field in header if field]
        if len(set(fields)) != len(fields) or len(fields) < 2:
            raise ValueError("请检查表头，需有学号和至少一个可更新字段，每个字段只出现一次")
    elif upload or any(header):
        raise ValueError("导入问卷文件必须有学号表头，请核对列名")
    else:
        header = ["student_id", "name", "password"]
    for index, row in enumerate(rows[1:] if labeled else rows, 2 if labeled else 1):
        values = ["" if cell is None else str(cell).strip() for cell in row]
        if not any(values):
            continue
        if len(values) > len(header) and any(values[len(header):]):
            yield index, {}, "列数多于表头；问卷数据请附表头"
            continue
        fields = {key: value for key, value in zip(header, values) if key and value}
        if not labeled and len(fields.get("password", "")) == 11 and fields["password"].isdigit():
            yield index, {}, "第三列可能是手机号，请使用表头明确列名"
            continue
        yield index, fields, ""
