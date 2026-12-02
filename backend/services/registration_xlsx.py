"""Map current questionnaire columns to the existing registration payload."""

from backend.services.batch_xlsx import list_value
from backend.services.questionnaires import record_categories
from backend.services.session_allocation import session_config


def registration_columns(template):
    columns = [("学号", "student_id", None), ("报名时间", "submit_time", None)]
    config = session_config(template)
    for slot in config["slots"] if config and len(config["slots"]) > 1 else []:
        label = " ".join((slot["name"] or "未命名场次").split())
        columns.append((f"场次顺位：{label} [{slot['id']}]", "slot", slot["id"]))
    for category in record_categories(template):
        columns.append((f"类别顺位：{category}", "category", category))
    for question in template.custom_questions or []:
        if question["question_type"] != "description":
            label = " ".join(question["question_text"].split())[:70]
            columns.append((f"题目：{label} [{question['question_id']}]", "question", question))
    return columns


def registration_row(line, values, columns):
    data = {"custom_answers": {}}
    ranks = {"slot": [], "category": []}
    for label, kind, field in columns:
        value = values.get(label)
        if not value:
            continue
        if kind in ranks:
            if not value.isascii() or not value.isdigit() or len(value) > 6 or int(value) < 1:
                raise ValueError(f"第 {line} 行「{label}」须填写从 1 开始的整数顺位")
            ranks[kind].append((int(value), field))
        elif kind == "question":
            if field["question_type"] in {"multiple_choice", "ranking"}:
                value = list_value(value, field.get("options", []))
            data["custom_answers"][field["question_id"]] = {"answer": value}
        else:
            data[kind] = value
    for kind, key in (("slot", "session_choices"), ("category", "category_preferences")):
        ordered = sorted(ranks[kind])
        if [n for n, _ in ordered] != list(range(1, len(ordered) + 1)):
            raise ValueError(f"第 {line} 行的顺位必须从 1 连续填写，不能重复")
        if ordered:
            data[key] = [item for _, item in ordered]
    return data
