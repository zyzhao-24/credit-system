"""One questionnaire answer per Excel cell; lists use ordered JSON strings."""

import json
from collections import Counter
from datetime import datetime

from backend.services.questionnaires import datetime_answer_format, record_categories
from backend.services.session_allocation import session_config


def answer_cell(answer):
    if isinstance(answer, list):
        return json.dumps(answer, ensure_ascii=False)
    return None if answer is None else str(answer)


def question_header(question):
    title = " ".join(question["question_text"].split())[:70]
    return f"题目：{title} [{question['question_id']}]"


def session_values(slots):
    names = Counter(s["name"] for s in slots)
    ids = {s["id"] for s in slots}
    return {s["id"]: s["name"] if s["name"] and names[s["name"]] == 1 and s["name"] not in ids else s["id"]
            for s in slots}


def registration_columns(template):
    columns = [("学号", "student_id", None), ("报名时间", "submit_time", None)]
    slots = session_config(template)["slots"]
    if len(slots) > 1:
        columns.append(("场次志愿", "session_choices", slots))
    categories = record_categories(template)
    if categories:
        columns.append(("意向学分类别", "category_preferences", categories))
    for question in template.custom_questions or []:
        if question["question_type"] != "description":
            columns.append((question_header(question), "question", question))
    return columns


def registration_notes(columns):
    notes = {}
    for label, kind, field in columns:
        if kind == "session_choices":
            options = session_values(field)
            notes[label] = "按意愿列出可参加的场次，留空待补。可填场次 ID 或唯一名称。可复制后调整：" + answer_cell(list(options.values()))
            ids_used = [f"{slot['id']}：{slot['name'] or '未命名场次'} {slot['time']}".rstrip()
                        for slot in field if options[slot["id"]] == slot["id"]]
            if ids_used:
                notes[label] += "\n" + "\n".join(ids_used)
        elif kind == "category_preferences":
            notes[label] = "按意愿列出所选场次涉及的全部类别。可选类别：" + answer_cell(field)
        elif kind == "question":
            qtype = field["question_type"]
            if qtype in {"ranking", "multiple_choice"}:
                rule = "全部选项按顺序排列" if qtype == "ranking" else "只列出选中的选项"
                notes[label] = rule + "，使用 JSON 数组。可选值：" + answer_cell(field["options"])
            elif qtype == "single_choice":
                notes[label] = "填一个选项：" + answer_cell(field["options"])
            elif qtype in {"date", "datetime"}:
                fmt = "%Y-%m-%d" if qtype == "date" else datetime_answer_format(field)
                notes[label] = "填写示例：" + datetime(2026, 12, 1, 9, 30).strftime(fmt)
    return notes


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
            data["custom_answers"][field["question_id"]] = {"answer": value}
        else:
            data[kind] = value
    return data
