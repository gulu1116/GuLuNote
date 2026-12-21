"""按日或按月聚合周历、月历、年历。未来落点先于月份过滤。"""

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from fastapi import Request
from sqlalchemy import func, select

from app.core.errors import require
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.main import response

from . import actions, dates
from .schema import tasks


def window(view, anchor, today):
    require(1000 <= anchor.year < 9999, "INVALID_INPUT", "Invalid date", 422)
    if view == "week":
        return dates.period("week", anchor - timedelta(days=anchor.weekday()))
    if view == "year":
        return dates.period("year", anchor.replace(month=1, day=1))
    start, stop = dates.period("month", anchor.replace(day=1))
    if view == "future":
        require(today < stop, "INVALID_INPUT", "Future months only", 422)
        start = max(start, today)
    return start, stop


def placement(view, task, facts, days, zone):
    if view == "year":
        for month in days:
            if dates.in_view(task, "month", month, zone):
                yield month, "month"
        return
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
    if not (facts["start_day"] or facts["end_day"]):
        return
    for day in days:
        if dates.in_view(task, "day", day, zone):
            yield day, "interval"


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
    if view == "year":
        days = {start.replace(month=i): [] for i in range(1, 13)}
    else:
        days = {start + timedelta(days=i): [] for i in range((stop - start).days)}
    revision = str(
        conn.scalar(select(func.sum(tasks.c.revision)).where(tasks.c.library_id == lid)) or 0
    )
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
    cells = {str(day): items for day, items in days.items()}
    if view != "schedule":
        cells["goals"] = []
    require(not page or page in cells, "SEARCH_CHANGED", "Check day")
    timed = defaultdict(list)
    moved = {}
    visible, conflicts = set(), set()
    reschedule = 0
    done = set()
    for task in actions.collect(conn, lid, query, include_done):
        tid = task["id"]
        if task["completed_at"]:
            done.add(tid)
            task = dict(task, completed_at=None, status=task["previous_status"])
        facts = dates.facts(task, clock)
        reschedule += int(tid not in done and facts["reschedule"])
        if view in ("week", "month", "year") and not dates.in_view(
            task, view, start, clock.timezone
        ):
            continue
        positions = list(placement(view, task, facts, days, clock.timezone))
        if not positions and "goals" in cells and task["plan_kind"] in ("week", "month", "year"):
            a, b = dates.period(task["plan_kind"], task["plan_start"])
            if view != "future" or (
                a < stop
                and start < b
                and not facts["reschedule"]
                and facts["group"] != "overdue"
                and not (facts["start_day"] or facts["end_day"])
            ):
                cells["goals"].append([str(a), task["plan_kind"], tid])
        for day, kind in positions:
            visible.add(tid)
            moved[tid] = kind
            if tid not in done and facts["conflict"]:
                conflicts.add(tid)
            moment = task["start_utc"] or task["end_utc"]
            if moment and tid not in done:
                end = task["end_utc"] or moment
                timed[day].append((moment, max(end, moment + timedelta(microseconds=1)), tid))
            days[day].append(
                [
                    str(
                        facts["start_day"]
                        or facts["day_a"]
                        or facts["end_day"]
                        or task["plan_start"]
                    )
                    if view == "year"
                    else "",
                    task["task_type"] != "schedule",
                    moment is None,
                    str(moment or ""),
                    task["status"] != "Doing",
                    str(task["created_at"]),
                    tid,
                ]
            )
    for ranges in timed.values():
        conflicts.update(overlaps(ranges))
    pages = {}
    ids = set()
    for name in [page] if page else cells:
        keys = sorted(k for k in cells[name] if not last or k > last)
        selected = [k[-1] for k in keys[:limit]]
        ids.update(selected)
        more = (
            actions.token(secret, [*key, name], clock, keys[limit - 1])
            if len(keys) > limit
            else None
        )
        pages[name] = dict(
            items=selected,
            total=len(cells[name]),
            done=sum(k[-1] in done for k in cells[name]),
            next_cursor=more,
        )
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
    placed = visible | {k[-1] for k in cells.get("goals", [])}
    return dict(
        **clock.public(),
        library_id=lid,
        library_epoch=lib["epoch"],
        list_revision=revision,
        view=view,
        start=str(start),
        stop=str(stop),
        total=len(visible),
        visible=len(placed),
        done=len(placed & done),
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
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            return response(
                request, plan(db, conn, view, anchor_date, limit, day, cursor, q, include_done)
            )
