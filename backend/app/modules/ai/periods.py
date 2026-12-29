"""Calendar ranges interpreted from local questions."""

import re
from calendar import monthrange
from datetime import date, timedelta

from app.modules.tasks import dates
from . import retrieval

DAY = timedelta(days=1)


def rolling_window(text, today):
    match = re.search(
        r"(?:最近|过去|近|此前)\s*(\d{1,4}|十二|[一两二三四五六七八九十半])\s*个?\s*(天|日|周|星期|月|年)",
        text,
    )
    if not match:
        return None
    number, unit = match.groups()
    if number == "半" and unit == "年":
        number, unit = "6", "月"
    units = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
             "七": 7, "八": 8, "九": 9, "十": 10, "十二": 12}
    size = int(number) if number.isdecimal() else units.get(number, 0)
    if not size:
        return None
    # Include today and exclude the corresponding date in the previous period.
    if unit in ("年", "月"):
        months = size * (12 if unit == "年" else 1)
        year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
        if year < 1:
            return None
        before = date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))
    else:
        before = today - size * (7 if unit in ("周", "星期") else 1) * DAY
    return "rolling", before + DAY, today + DAY


def window(question, today):
    text = retrieval.norm(question)
    if rolling := rolling_window(text, today):
        return rolling
    for offset, label in enumerate(("昨天", "今天", "明天", "后天"), -1):
        if label in text:
            first = today + offset * DAY
            return "day", first, first + DAY
    match = re.search(r"(上|本|这|下|当)(?:个)?(星期|礼拜|周|月|年)|去年|今年|明年|this week", text)
    if match:
        label = match[0]
        delta = -1 if label[0] in "上去" else 1 if label[0] in "下明" else 0
        if label.endswith("月"):
            year, month = divmod(today.year * 12 + today.month - 1 + delta, 12)
            view, first = "month", date(year, month + 1, 1)
        elif label.endswith("年"):
            view, first = "year", date(today.year + delta, 1, 1)
        else:
            view, first = "week", dates.first_day("week", today) + DAY * (7 * delta)
        return view, *dates.period(view, first)
    match = re.search(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)", text)
    if match:
        try:
            first = date.fromisoformat(match[1])
            if 1000 <= first.year < 9999:
                return "day", first, first + DAY
        except ValueError:
            pass
    return None
