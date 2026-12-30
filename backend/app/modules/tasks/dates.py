"""库区决定日历边界。日期不作时区换算，分钟按 UTC 时刻比较。"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
import re
from zoneinfo import ZoneInfo

from app.core.errors import require
from app.core.types import iso, now
from app.modules import features
from app.modules.captures.calendar import day_key


@dataclass(frozen=True)
class Clock:
    timezone: str
    as_of: datetime = field(default_factory=lambda: now())

    @classmethod
    def read(cls, conn, library):
        return cls(features.setting(conn, library, "timezone"))

    @cached_property
    def today(self):
        return day_key(self.as_of, self.timezone)

    def public(self):
        return dict(timezone=self.timezone, today=str(self.today), as_of=iso(self.as_of))


def local(moment, zone):
    return moment.replace(tzinfo=UTC).astimezone(ZoneInfo(zone))


def day_range(start, end):
    """Calendar days including both endpoints."""
    day = timedelta(days=1)
    return (start + day * i for i in range((end - start).days + 1))


def midnight(day, zone):
    return datetime.combine(day, time(), ZoneInfo(zone)).astimezone(UTC).replace(tzinfo=None)


def parse(value, zone):
    if value is None:
        return None, None, None
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            day = date.fromisoformat(value)
            if 1000 <= day.year < 9999:
                return day, None, None
        elif re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?:Z|[+-]\d\d:[0-5]\d)", value):
            entered = datetime.fromisoformat(value)
            instant = entered.astimezone(UTC).replace(tzinfo=None)
            actual = local(instant, zone)
            if (
                1000 <= instant.year < 9999
                and actual.utcoffset() == entered.utcoffset()
                and actual.replace(tzinfo=None) == entered.replace(tzinfo=None)
            ):
                return None, instant, zone
    except (ValueError, OverflowError):
        pass
    require(False, "INVALID_INPUT", "Check date and offset in the library timezone", 422)


def endpoint(t, prefix, timezone=None):
    instant = t.get(prefix + "_utc")
    if instant is not None:
        return local(instant, timezone or t[prefix + "_timezone"]).isoformat(timespec="minutes")
    day = t.get("start_date" if prefix == "start" else "due_date")
    return str(day) if day else None


def stamp(t):
    return dict(
        plan_kind=t["plan_kind"],
        plan_start=str(t["plan_start"]) if t["plan_start"] else None,
        start_at=endpoint(t, "start"),
        end_at=endpoint(t, "end"),
    )


def bounds(t, zone):
    s, e = t.get("start_utc"), t.get("end_utc")
    if t.get("start_date"):
        s = midnight(t["start_date"], zone)
    if t.get("due_date"):
        e = midnight(t["due_date"] + timedelta(days=1), zone)
    return s, e


def apply_endpoints(old, changes, zone):
    updates = {}
    for prefix, key in (("start", "start_date"), ("end", "due_date")):
        name = prefix + "_at"
        if name in changes:
            day, instant, original = parse(changes[name], zone)
            if prefix == "end" and key in changes:
                require(
                    not instant and changes[key] == day, "INVALID_INPUT", "Conflicting end", 422
                )
            updates.update({key: day, prefix + "_utc": instant, prefix + "_timezone": original})
        elif key in changes:
            require(not old.get("end_utc"), "REVISION_CONFLICT", "Keep precise end time")
            day = changes[key]
            require(not day or 1000 <= day.year < 9999, "INVALID_INPUT", "Invalid deadline", 422)
            updates[key] = day
    return updates


def validate(t, zone):
    s, e = bounds(t, zone)
    require(t["task_type"] != "schedule" or s or e, "INVALID_INPUT", "Schedule needs time", 422)
    require(
        not s or not e or s < e or (s == e and not t.get("due_date")),
        "INVALID_INPUT",
        "End precedes start",
        422,
    )
    require(not (s and t["plan_kind"] == "day"), "PREVIEW_REQUIRED", "Review original plan")
    return s, e


def facts(t, clock, times=None):
    zone, today = clock.timezone, clock.today
    start, end = times or bounds(t, zone)
    s = t.get("start_date") or (day_key(start, zone) if start else None)
    e = t.get("due_date") or (day_key(end, zone) if end else None)
    a = t["plan_start"] if t["plan_kind"] == "day" else None
    active = not any(t.get(k) for k in ("completed_at", "trashed_at", "cancelled_at"))
    point = s or a
    group = None
    if active:
        if end and clock.as_of >= end:
            group = "overdue"
        elif e and (e == today or a == today or (s and s <= today <= e)):
            group = "ending"
        elif not e and point == today:
            group = "starting"
    goal = t["plan_kind"] in ("week", "month", "year")
    landing = next((d for d in (s, a, e) if d and d >= today), None)
    return dict(
        group=group,
        missed=bool(active and not group and point and point < today),
        unplanned=not (s or e or a or goal),
        reschedule=bool(active and goal and period(t["plan_kind"], t["plan_start"])[1] <= today),
        conflict=bool(a and e and a > e),
        landing=landing if active and group != "overdue" else None,
        ongoing=bool(s and s < today and end and end > clock.as_of),
        start_day=s,
        end_day=e,
        day_a=a,
    )


def first_day(view, anchor):
    if view == "week":
        return anchor - timedelta(days=anchor.weekday())
    if view == "month":
        return anchor.replace(day=1)
    if view == "year":
        return anchor.replace(month=1, day=1)
    require(view == "day", "INVALID_INPUT", "Invalid view", 422)
    return anchor


class Window:
    """Half-open calendar range and its UTC boundaries, shared by all tasks in a view."""

    RANK = {"day": 0, "week": 1, "month": 2, "year": 3}

    def __init__(self, start, stop, zone, view=None):
        self.start, self.stop = start, stop
        self.left, self.right = midnight(start, zone), midnight(stop, zone)
        self.rank = self.RANK.get(view)

    def matches(self, task, times):
        s, e = times
        if s and e and s != e:
            if s < self.right and self.left < e:
                return True
        elif task.get("due_date"):
            if self.start <= task["due_date"] < self.stop:
                return True
        elif (s or e) and self.left <= (s or e) < self.right:
            return True
        kind = task["plan_kind"]
        if kind == "none" or (self.rank is not None and self.RANK[kind] > self.rank):
            return False
        start, stop = period(kind, task["plan_start"])
        return start < self.stop and self.start < stop


def view_window(view, anchor, zone):
    start, stop = period(view, first_day(view, anchor))
    return Window(start, stop, zone, view)


def in_view(t, view, anchor, zone="Asia/Shanghai"):
    if view == "all":
        return True
    if view == "none":
        s, e = bounds(t, zone)
        return not s and not e and t["plan_kind"] == "none"
    return view_window(view, anchor, zone).matches(t, bounds(t, zone))


def period(kind, start):
    try:
        return _period(kind, start)
    except (ValueError, OverflowError):
        require(False, "INVALID_INPUT", "计划日期超出可表示范围", 422)


def _period(kind, start):
    if kind == "none":
        return None, None
    require(start is not None, "INVALID_INPUT", "计划日期不能为空", 422)
    if kind == "day":
        return start, start + timedelta(days=1)
    if kind == "week":
        require(start.weekday() == 0, "INVALID_INPUT", "周计划必须从周一开始", 422)
        return start, start + timedelta(days=7)
    if kind == "month":
        require(start.day == 1, "INVALID_INPUT", "月计划必须从月首开始", 422)
        return start, date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    require(
        kind == "year" and start.month == start.day == 1,
        "INVALID_INPUT",
        "年计划必须从年首开始",
        422,
    )
    return start, date(start.year + 1, 1, 1)
