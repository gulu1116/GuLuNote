"""按日或按月聚合周历、月历、年历。未来落点先于月份过滤。"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter

from app.core.errors import require
from app.infrastructure import lan_scope
from app.http import response

from . import actions, dates
from .listing import revision as list_revision
from .read import calendar_candidates


def window(view, anchor, today):
    require(1000 <= anchor.year < 9999, "INVALID_INPUT", "Invalid date", 422)
    kind = view if view in ("week", "year") else "month"
    start, stop = dates.period(kind, dates.first_day(kind, anchor))
    if view == "future":
        require(today < stop, "INVALID_INPUT", "Future months only", 422)
        start = max(start, today)
    return start, stop


def calendar_cells(view, days, zone):
    if view == "future":
        return dict.fromkeys(days)
    kind = "month" if view == "year" else "day"
    return {day: dates.Window(*dates.period(kind, day), zone, kind) for day in days}


def placement(view, task, facts, days, times):
    if view == "future":
        if facts["landing"] in days:
            yield facts["landing"], "landing"
        return
    if view == "schedule" and task["task_type"] != "schedule":
        return
    if view in ("week", "month") and facts["day_a"] in days:
        yield facts["day_a"], "arrangement"
        return
    if not facts["start_day"] and view in ("week", "month") and facts["end_day"] in days:
        yield facts["end_day"], "deadline"
        return
    if view != "year" and not (facts["start_day"] or facts["end_day"]):
        return
    kind = "month" if view == "year" else "interval"
    start, end = times
    if task["plan_kind"] == "none" and (not start or not end or start == end):
        # An unplanned point can match just one cell. Confirm its UTC bounds:
        # a skipped civil date can place local midnight in a different cell.
        day = facts["start_day"] or facts["end_day"]
        if day and view == "year":
            day = day.replace(day=1)
        if day in days and days[day].matches(task, times):
            yield day, kind
            return
    for day, cell in days.items():
        if cell.matches(task, times):
            yield day, kind


def sort_key(task, facts, view, moment):
    first = facts["start_day"] or facts["day_a"] or facts["end_day"] or task["plan_start"]
    return [
        str(first) if view == "year" else "",
        task["task_type"] != "schedule",
        moment is None,
        str(moment or ""),
        task["status"] != "Doing",
        str(task["created_at"]),
        task["id"],
    ]


def overlaps(intervals):
    """按开始时刻扫描。相邻区间不冲突，单点与同刻开始算冲突。"""
    previous = None
    conflicts = set()
    for start, end, tid in sorted(intervals):
        if previous and previous[0] > start:
            conflicts.update((previous[1], tid))
        previous = max((end, tid), previous) if previous else (end, tid)
    return conflicts


def plan(db, conn, view, anchor, limit, page, cursor, query, include_done=False):
    require(10 <= limit <= 50 and limit % 5 == 0, "INVALID_INPUT", "Check day size", 422)
    require(not cursor or page, "SEARCH_CHANGED", "Select a day")
    lib = db.identity(conn)
    lid = lib["id"]
    current = dates.Clock.read(conn, lib)
    start, stop = window(view, anchor or current.today, current.today)
    dates_in_view = (
        (start.replace(month=i) for i in range(1, 13)) if view == "year" else
        (start + timedelta(days=i) for i in range((stop - start).days))
    )
    days = calendar_cells(view, dates_in_view, current.timezone)
    revision = list_revision(conn, lid)
    secret = lan_scope.session_key(db.config.root)
    query = query.strip()
    key = [
        "plan/v1",
        lid,
        lib["epoch"],
        str(current.today),
        current.timezone,
        view,
        str(start),
        limit,
        revision,
        query,
        include_done,
    ]
    clock, last = actions.resume(cursor, secret, current, [*key, page])
    cells = {day: actions.Page(limit, last) for day in days if not page or str(day) == page}
    if view != "schedule":
        cells["goals"] = actions.Page(limit if not page or page == "goals" else 0, last)
    require(not page or any(c.limit for c in cells.values()), "SEARCH_CHANGED", "Check day")
    timed = defaultdict(list)
    total = 0
    conflicts = set()
    reschedule = done = 0
    scope = dates.Window(start, stop, clock.timezone, view)
    candidates = calendar_candidates(scope, view)
    for task, completed, _ in actions.collect(conn, lid, query, include_done, calendar=candidates):
        tid = task["id"]
        times = dates.bounds(task, clock.timezone)
        facts = dates.facts(task, clock, times)
        reschedule += int(not completed and facts["reschedule"])
        if view in dates.GOALS and not scope.matches(task, times):
            continue
        positions = list(placement(view, task, facts, days, times))
        if not positions and "goals" in cells and task["plan_kind"] in dates.GOALS:
            a, b = dates.period(task["plan_kind"], task["plan_start"])
            if view != "future" or (
                a < stop
                and start < b
                and not facts["reschedule"]
                and facts["group"] != "overdue"
                and not (facts["start_day"] or facts["end_day"])
            ):
                cells["goals"].add([str(a), task["plan_kind"], tid], completed, "goal")
        if not positions:
            continue
        total += 1
        done += bool(completed)
        if not completed and facts["conflict"]:
            conflicts.add(tid)
        moment = task["start_utc"] or task["end_utc"]
        interval = None
        if moment and not completed:
            end = task["end_utc"] or moment
            interval = (moment, max(end, moment + timedelta(microseconds=1)), tid)
        order = None
        for day, kind in positions:
            if interval:
                timed[day].append(interval)
            cell = cells.get(day)
            if not cell:
                continue
            if order is None:
                order = sort_key(task, facts, view, moment)
            cell.add(order, completed, kind)
    for ranges in timed.values():
        conflicts.update(overlaps(ranges))
    pages = actions.pages(db, conn, lib, cells, secret, key, clock, conflicts=conflicts)
    goals = cells.get("goals")
    return dict(
        **clock.public(),
        library_id=lid,
        library_epoch=lib["epoch"],
        list_revision=revision,
        view=view,
        start=str(start),
        stop=str(stop),
        total=total,
        visible=total + (goals.total if goals else 0),
        done=done + (goals.done if goals else 0),
        conflicts=len(conflicts),
        reschedule=reschedule,
        days=pages,
    )


class CalendarResponse(JSONResponse):
    """Encode the calendar's scalar JSON fields directly as UTF-8, even for multi-day rows."""

    render = TypeAdapter(object).dump_json


def register(app):
    db = app.state.db

    @app.get("/api/v1/actions/plan")
    def read_plan(
        request: Request,
        view: Literal["week", "month", "year", "future", "schedule"] = "week",
        anchor_date: date | None = None,
        limit: int = 10,
        day: str | None = None,
        cursor: str | None = None,
        q: str = "",
        include_done: bool = False,
    ):
        with db.snapshot() as conn:
            return response(
                request, plan(db, conn, view, anchor_date, limit, day, cursor, q, include_done),
                response_class=CalendarResponse,
            )
