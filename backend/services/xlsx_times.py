"""Translate between Excel dates, ISO wall times and questionnaire display styles."""

from datetime import date, datetime, time, timedelta, timezone

from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.datetime import CALENDAR_MAC_1904, from_excel

from backend.services.questionnaires import DATETIME_FORMATS, datetime_answer_format


BEIJING = timezone(timedelta(hours=8))
EXCEL_FORMATS = {"date": "yyyy-mm-dd", "month": "yyyy-mm", "time": "hh:mm",
                 "datetime-local": 'yyyy-mm-dd"T"hh:mm', "timestamp": 'yyyy-mm-dd"T"hh:mm:ss'}
EXAMPLES = {"date": "2026-12-01", "month": "2026-12", "time": "09:30",
            "datetime-local": "2026-12-01T09:30", "timestamp": "2026-12-01T09:30:00"}


def question_mode(q):
    if q["question_type"] == "date":
        return "date"
    if q["question_type"] == "datetime":
        return q.get("datetime_mode", "datetime-local")
    return None


def native_cell_text(value, mode, epoch, number_format):
    serial = type(value) in (int, float)
    if serial:
        if value < 0:
            raise ValueError("Excel 日期序号不能为负数")
        value = from_excel(value, epoch)
    # openpyxl represents serials below 1 as a time, including the first day
    # of a 1904 workbook. Preserve that date for date-bearing columns.
    if (isinstance(value, time) and epoch == CALENDAR_MAC_1904 and mode != "time"
            and (serial or is_datetime(number_format) in {"date", "datetime"})):
        value = datetime.combine(epoch.date(), value)
    if isinstance(value, datetime):
        if mode == "time":
            value = value.time()
        elif mode in {"month", "date"}:
            value = value.date()
    if isinstance(value, date) and mode == "month":
        return value.strftime("%Y-%m")
    if type(value) is date and mode in {"timestamp", "datetime-local"}:
        return datetime.combine(value, time()).isoformat()
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return value


def _read_date(text):
    text = text.replace("/", "-").replace(".", "-").replace("年", "-").replace("月", "-").removesuffix("日")
    parts = text.split("-")
    if len(parts) == 3 and len(parts[-1]) == 4:
        first, second, year = map(int, parts)
        if first > 12:
            return date(year, second, first)
        if second > 12 or first == second:
            return date(year, first, second)
        raise ValueError("日月顺序不明确，请使用年在前的日期")
    return datetime.strptime(text, "%Y-%m-%d").date()


def _read_clock(text):
    if "时" in text:
        text = text.replace("时", ":").removesuffix("分").replace("分", ":").removesuffix("秒")
    try:
        return time.fromisoformat(text)
    except ValueError:
        for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p"):
            try:
                return datetime.strptime(text, fmt).time()
            except ValueError:
                continue
        raise ValueError("时间无效") from None


def parse_xlsx_time(value, mode):
    text = value.strip()
    if mode == "month":
        month = text.replace("/", "-").replace(".", "-").replace("年", "-").removesuffix("月")
        return datetime.strptime(month, "%Y-%m")
    if mode == "date":
        return datetime.combine(_read_date(text), time())
    if mode == "time":
        parsed = datetime.combine(date(2000, 1, 1), _read_clock(text))
    else:
        parts = text.replace("T", " ", 1).split(maxsplit=1)
        if not parts or (len(parts) == 1 and mode != "timestamp"):
            raise ValueError("请同时填写日期和时间")
        parsed = datetime.combine(_read_date(parts[0]), _read_clock(parts[1]) if len(parts) > 1 else time())
    return parsed.astimezone(BEIJING).replace(tzinfo=None) if parsed.tzinfo else parsed


def question_time_text(value, question, *, for_export=False):
    mode = question_mode(question)
    parsed = parse_xlsx_time(value, mode)
    fmt = DATETIME_FORMATS[mode] if for_export or question["question_type"] == "date" else datetime_answer_format(question)
    return parsed.strftime(fmt)
