"""按日或按月聚合周历、月历、年历。未来落点先于月份过滤。"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from fastapi import Request

from app.core.errors import require
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.http import response

from . import actions, dates
from .listing import revision as list_revision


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
    for day, cell in days.items():
        if cell.matches(task, times):
            yield day, "month" if view == "year" else "interval"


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
    secret = lan_scope.scoped(session_secret(db.config.root), lan_scope.opening.get())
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
    names = [str(day) for day in days]
    if view != "schedule":
        names.append("goals")
    cells = {n: actions.Page(limit if not page or n == page else 0, last) for n in names}
    require(not page or page in cells, "SEARCH_CHANGED", "Check day")
    timed = defaultdict(list)
    moved = {}
    conflicts = set()
    reschedule = done = 0
    scope = dates.Window(start, stop, clock.timezone, view) if view in ("week", "month", "year") else None
    for task in actions.collect(conn, lid, query, include_done):
        tid = task["id"]
        completed = task["completed_at"]
        if completed:
            task = dict(task, completed_at=None, status=task["previous_status"])
        times = dates.bounds(task, clock.timezone)
        facts = dates.facts(task, clock, times)
        reschedule += int(not completed and facts["reschedule"])
        if scope and not scope.matches(task, times):
            continue
        positions = list(placement(view, task, facts, days, times))
        if not positions and "goals" in cells and task["plan_kind"] in ("week", "month", "year"):
            a, b = dates.period(task["plan_kind"], task["plan_start"])
            if view != "future" or (
                a < stop
                and start < b
                and not facts["reschedule"]
                and facts["group"] != "overdue"
                and not (facts["start_day"] or facts["end_day"])
            ):
                cells["goals"].add([str(a), task["plan_kind"], tid], completed)
        if not positions:
            continue
        done += bool(completed)
        if not completed and facts["conflict"]:
            conflicts.add(tid)
        moment = task["start_utc"] or task["end_utc"]
        interval = None
        if moment and not completed:
            end = task["end_utc"] or moment
            interval = (moment, max(end, moment + timedelta(microseconds=1)), tid)
        first = facts["start_day"] or facts["day_a"] or facts["end_day"] or task["plan_start"]
        order = [
            str(first) if view == "year" else "",
            task["task_type"] != "schedule",
            moment is None,
            str(moment or ""),
            task["status"] != "Doing",
            str(task["created_at"]),
            tid,
        ]
        for day, kind in positions:
            moved[tid] = kind
            if interval:
                timed[day].append(interval)
            cells[str(day)].add(order, completed)
    for ranges in timed.values():
        conflicts.update(overlaps(ranges))
    pages, ids = actions.pages(cells, [page] if page else names, secret, key, clock)
    rows = actions.materialize(db, conn, lib, ids, clock)
    for name, cell in pages.items():
        cell["items"] = [
            dict(
                rows[tid],
                placement="goal" if name == "goals" else moved[tid],
                time_conflict=tid in conflicts,
            )
            for tid in cell["items"]
        ]
    goals = cells.get("goals")
    return dict(
        **clock.public(),
        library_id=lid,
        library_epoch=lib["epoch"],
        list_revision=revision,
        view=view,
        start=str(start),
        stop=str(stop),
        total=len(moved),
        visible=len(moved) + (goals.total if goals else 0),
        done=done + (goals.done if goals else 0),
        conflicts=len(conflicts),
        reschedule=reschedule,
        days=pages,
    )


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
                request, plan(db, conn, view, anchor_date, limit, day, cursor, q, include_done)
            )
