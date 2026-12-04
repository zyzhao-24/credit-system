"""One questionnaire answer per Excel cell; lists use ordered JSON strings."""

import json
from collections import Counter
from copy import copy
from typing import NamedTuple

from openpyxl.comments import Comment
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from backend.services.exporters import excel_value
from backend.services.questionnaires import record_categories
from backend.services.session_allocation import session_config
from backend.services.xlsx_times import EXAMPLES, EXCEL_FORMATS, question_mode, question_time_text


def answer_cell(answer):
    if isinstance(answer, list):
        return json.dumps(answer, ensure_ascii=False)
    return None if answer is None else str(answer)


def question_header(question):
    title = " ".join(question["question_text"].split())[:70]
    return f"题目：{title} [{question['question_id']}]"


def export_answer(value, question):
    if value and question_mode(question):
        try:
            return question_time_text(str(value), question, for_export=True)
        except (ValueError, OverflowError):
            pass  # Preserve unparseable historical answers in the export.
    return answer_cell(value)


def session_values(slots):
    names = Counter(s["name"] for s in slots)
    ids = {s["id"] for s in slots}
    return {s["id"]: s["name"] if s["name"] and names[s["name"]] == 1 and s["name"] not in ids else s["id"]
            for s in slots}


def registration_columns(template, *, show_slot_categories=False):
    columns = [("学号", "student_id", None), ("报名时间", "submit_time", None)]
    slots = session_config(template)["slots"]
    if len(slots) > 1:
        if show_slot_categories:
            by_record = {}
            for slot in slots:
                if slot["record_id"] not in by_record:
                    by_record[slot["record_id"]] = record_categories(template, [slot["id"]])
            slots = [{**s, "categories": by_record[s["record_id"]]} for s in slots]
        columns.append(("场次志愿", "session_choices", slots))
    categories = record_categories(template)
    if categories:
        columns.append(("意向学分类别", "category_preferences", categories))
    for question in template.custom_questions or []:
        if question["question_type"] != "description":
            columns.append((question_header(question), "question", question))
    return columns


class ColumnGuide(NamedTuple):
    note: str
    validation: DataValidation
    options: tuple | list = ()


def _array_guide(rule, options, cell):
    # Excel can check the outer brackets without a macro; the importer parses
    # JSON and validates the actual members, their completeness and uniqueness.
    text = f"TRIM(CLEAN({cell}))"
    check = DataValidation(type="custom", formula1=f'AND(LEFT({text},1)="[",RIGHT({text},1)="]")')
    return ColumnGuide(rule + " 填 JSON 字符串数组，不能重复；上传时核对内容。", check, options)


def _time_guide(mode, cell, note):
    # Excel's parsing of text depends on the user's regional settings. Warn
    # instead of blocking ISO or legacy text that the server can parse.
    value = f'SUBSTITUTE({cell},"T"," ")'
    if mode == "month":
        value = f'({value}&"-01")'
    text_check = f'TIMEVALUE({value})' if mode == "time" else f'VALUE({value})'
    numeric = f'AND({cell}>=0,{cell}<DATE(9999,12,31)+1)'
    formula = f'IF(ISNUMBER({cell}),{numeric},IFERROR(ISNUMBER({text_check}),FALSE))'
    check = DataValidation(type="custom", formula1=formula, errorStyle="warning")
    check.error = "Excel 未识别此值。请核对日期时间；合法的 ISO 或常见日期文本也可继续，上传时会校验。"
    return ColumnGuide(note + " ISO 示例：" + EXAMPLES[mode] + "。也可用 Excel 日期时间单元格或年在前的斜杠格式。", check)


def _column_guide(kind, field, cell):
    if kind == "student_id":
        return ColumnGuide("每行必填一个已建档学生的学号，保留前导零。上传时检查重号、已有报名及联系方式。",
                           DataValidation(type="custom", formula1=f"LEN(TRIM({cell}))>0", allowBlank=False))
    if kind == "submit_time":
        return _time_guide("timestamp", cell, "北京时间，截止前不能晚于当前时间。留空或截止后补录使用录入时间。")
    if kind == "session_choices":
        values = session_values(field)
        details = []
        for slot in field:
            value = values[slot["id"]]
            detail = f"{value}：{slot['name'] or '未命名场次'}" if value == slot["id"] else value
            if slot["time"]:
                detail += " " + slot["time"]
            if "categories" in slot:
                detail += " · 学分类别：" + answer_cell(slot["categories"])
            details.append(detail)
        rule = "按意愿排列可参加的场次，可填唯一名称或 ID；留空待补。"
        rule += "\n" + "\n".join(details)
        return _array_guide(rule, list(values.values()), cell)
    if kind == "category_preferences":
        return _array_guide("按意愿排列所选场次涉及的全部类别；留空采用默认顺序。多场次时可在场次志愿表头查看对应类别。",
                            field, cell)

    qtype = field["question_type"]
    optional = "学生作答必填，管理员补录可留空。" if field.get("required") else "可留空。"
    other = "自填项用「其他：」开头，后接 1 至 500 字，不能全为空白。" if field.get("allow_other") else ""
    if qtype in {"ranking", "multiple_choice"}:
        rule = "全部选项各列一次，顺序即排名。" if qtype == "ranking" else "只列选中的选项。"
        return _array_guide(optional + rule + other, field["options"], cell)
    if qtype in {"single_choice", "yes_no"}:
        options = field["options"] if qtype == "single_choice" else ["是", "否"]
        # With free-form choices Excel warns before accepting a typed answer.
        check = DataValidation(type="list", errorStyle="warning" if other else "stop")
        return ColumnGuide(optional + "从下拉列表选择一项。" + other, check, options)
    if qtype == "rating":
        limit = field.get("max_rating") or 5
        return ColumnGuide(f"{optional}填写 1 至 {limit} 的整数。", DataValidation(
            type="whole", operator="between", formula1=1, formula2=limit))
    if qtype == "number":
        lo, hi = field.get("min_value"), field.get("max_value")
        note = optional + "填写有限数字，可含小数。"
        if lo is not None:
            note += f"最小值 {lo:g}（含）。"
        if hi is not None:
            note += f"最大值 {hi:g}（含）。"
        if lo is None and hi is None:
            check = DataValidation(type="custom", formula1=f"ISNUMBER({cell})")
        elif lo is not None and hi is not None:
            check = DataValidation(type="decimal", operator="between", formula1=lo, formula2=hi)
        else:
            check = DataValidation(type="decimal", operator="greaterThanOrEqual" if hi is None else "lessThanOrEqual",
                                   formula1=lo if hi is None else hi)
        return ColumnGuide(note, check)
    if qtype in {"date", "datetime"}:
        return _time_guide(question_mode(field), cell, optional)
    limit = field.get("max_length") or 500
    format_hint = {"phone": "填写 11 位大陆手机号。", "email": "填写有效邮箱地址。",
                   "idcard": "填写 18 位身份证号，末位可为 X。", "regex": "须匹配正则：" + (field.get("pattern") or "")}
    return ColumnGuide(f"{optional}最多 {limit} 个字符。" + format_hint.get(field.get("format"), ""),
                       DataValidation(type="textLength", operator="lessThanOrEqual", formula1=limit))


def configure_registration_sheet(sheet, columns):
    book = sheet.parent
    options_sheet = None
    option_col = 0
    for col, (label, kind, field) in enumerate(columns, 1):
        letter = get_column_letter(col)
        guide = _column_guide(kind, field, letter + "2")
        check = guide.validation
        note = guide.note
        if guide.options:
            if options_sheet is None:
                options_sheet = book.create_sheet("可选项")
                options_sheet.freeze_panes = "A2"
                options_sheet.row_dimensions[1].height = sheet.row_dimensions[1].height
            option_col += 1
            header = options_sheet.cell(1, option_col, excel_value(label))
            source = sheet.cell(1, col)
            header.data_type = "s"
            header.font, header.fill, header.alignment = copy(source.font), copy(source.fill), copy(source.alignment)
            options_sheet.column_dimensions[header.column_letter].width = max(24, sheet.column_dimensions[letter].width)
            for row, option in enumerate(guide.options, 2):
                item = options_sheet.cell(row, option_col, excel_value(option))
                item.data_type = "s"
            note += "\n可选值：" + answer_cell(list(guide.options))
            if check.type == "list":
                name = f"Choices_{letter}"
                target = header.column_letter
                ref = f"{quote_sheetname(options_sheet.title)}!${target}$2:${target}${len(guide.options) + 1}"
                book.defined_names.add(DefinedName(name, attr_text=ref))
                check.formula1 = name
        if kind == "question" and field["question_type"] in {"rating", "number"}:
            sheet.column_dimensions[letter].number_format = "General"
        if kind == "question" and question_mode(field):
            sheet.column_dimensions[letter].number_format = EXCEL_FORMATS[question_mode(field)]
        note = excel_value(note)
        sheet.cell(1, col).comment = Comment(note, "填写说明", width=420, height=160)
        # Excel input messages have a 255 UTF-16 code-unit limit.
        encoded = note.encode("utf-16-le")
        check.prompt = note if len(encoded) <= 510 else encoded[:440].decode("utf-16-le", errors="ignore") + "…详见表头批注。"
        check.promptTitle = "填写说明"
        check.showInputMessage = True
        check.allowBlank = kind != "student_id"
        check.showErrorMessage = check.type is not None
        check.errorTitle = "请检查填写内容"
        if not check.error:
            check.error = "自填项须使用「其他：内容」，确认后将在上传时校验。" if check.errorStyle == "warning" else check.prompt
        sheet.add_data_validation(check)
        check.add(f"{letter}2:{letter}1048576")


def _read_list(value, line, label):
    error = f'第 {line} 行「{label}」请填写 JSON 字符串数组，例如 ["选项一", "选项二"]'
    try:
        items = json.loads(value)
    except (ValueError, RecursionError):
        raise ValueError(error) from None
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ValueError(error)
    if len(items) != len(set(items)):
        raise ValueError(f"第 {line} 行「{label}」包含重复选项")
    return items


def registration_row(line, values, columns):
    data = {"custom_answers": {}}
    for label, kind, field in columns:
        value = values.get(label)
        if not value:
            continue
        if kind == "session_choices":
            lookup = {name: sid for sid, name in session_values(field).items()}
            data[kind] = [lookup.get(item, item) for item in _read_list(value, line, label)]
        elif kind == "category_preferences":
            data[kind] = _read_list(value, line, label)
        elif kind == "question":
            if field["question_type"] in {"multiple_choice", "ranking"}:
                value = _read_list(value, line, label)
            elif question_mode(field):
                try:
                    value = question_time_text(value, field)
                except (ValueError, OverflowError):
                    raise ValueError(f"第 {line} 行「{label}」日期时间无效，示例：{EXAMPLES[question_mode(field)]}") from None
            data["custom_answers"][field["question_id"]] = {"answer": value}
        else:
            data[kind] = value
    return data
