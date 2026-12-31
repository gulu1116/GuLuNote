"""行动清单在同一只读快照分组、排序、计数。只为当前窗口装载说明和签名。"""

import base64
from bisect import insort
from datetime import date, datetime
import hmac
import json
from typing import Literal

from fastapi import Request
from sqlalchemy import case, func, or_, select

from app.core.errors import require
from app.core.types import canonical, digest
from app.infrastructure.schema import stream_dicts
from app.infrastructure import lan_scope
from app.http import response
from . import dates, links, listing
from .read import AVAILABLE_TASK, CALENDAR_FIELDS, OPEN_TASK, UNPLANNED
from .schema import tasks

EPOCH = datetime(1970, 1, 1)
MAIN = ("overdue", "ending", "starting")
REVIEW = ("missed", "reschedule", "unplanned")


def resume(cursor, key, current, binding):
    if not cursor:
        return current, None
    try:
        raw, signature = cursor.split(".")
        require(
            len(raw) < 600 and hmac.compare_digest(listing.signature(key, raw), signature),
            "SEARCH_CHANGED",
            "Reload the action list",
        )
        previous, stamp, last = json.loads(base64.urlsafe_b64decode(raw))
        instant = datetime.fromisoformat(stamp)
        require(
            previous == digest([binding, stamp])
            and instant.replace(second=0, microsecond=0)
            == current.as_of.replace(second=0, microsecond=0),
            "SEARCH_CHANGED",
            "Reload the action list",
        )
        return dates.Clock(current.timezone, instant), last
    except (ValueError, TypeError):
        require(False, "SEARCH_CHANGED", "Reload the action list")


def token(key, binding, clock, last):
    stamp = clock.as_of.isoformat()
    raw = base64.urlsafe_b64encode(
        canonical([digest([binding, stamp]), stamp, last]).encode()
    ).decode()
    return raw + "." + listing.signature(key, raw)


class Page:
    """Keep only this page's sort keys and placements while counting the whole group."""

    def __init__(self, limit, last):
        self.limit, self.last = limit, last
        self.total = self.done = 0
        self.entries = []
        self.more = False

    def add_action(self, task, name, times, completed):
        self.add(sort_key(task, name, times) if self.limit else None, completed)

    def add(self, key, completed, placement=None):
        self.total += 1
        self.done += bool(completed)
        if not self.limit or (self.last and key <= self.last):
            return
        if len(self.entries) == self.limit:
            self.more = True
            if key >= self.entries[-1][0]:
                return
            self.entries.pop()
        insort(self.entries, (key, placement))


def pages(db, conn, lib, groups, secret, binding, clock, *, conflicts=None):
    placements = {key[-1]: kind for group in groups.values() for key, kind in group.entries}
    rows = materialize(db, conn, lib, placements.keys(), clock)
    if conflicts is not None:
        # A task's placement kind and conflict flag are the same in every cell of a view.
        for tid, row in rows.items():
            row.update(placement=placements[tid], time_conflict=tid in conflicts)

    result = {}
    for key, group in groups.items():
        if not group.limit:
            continue
        name = str(key)
        items = [rows[order[-1]] for order, _ in group.entries]
        more = token(secret, [*binding, name], clock, group.entries[-1][0]) if group.more else None
        result[name] = dict(items=items, total=group.total, done=group.done, next_cursor=more)
    return result


def sort_key(t, group, times):
    start, end = times
    if group in ("ending", "overdue"):
        moment = int((end - EPOCH).total_seconds())
        order = [-moment if group == "overdue" else moment, -int(bool(t["due_date"]))]
    else:
        order = [int(not t["start_utc"]), str(start or t["plan_start"] or "")]
    return [
        *order,
        int(t["status"] != "Doing"),
        t["created_at"].isoformat(),
        t["id"],
    ]


def collect(conn, lid, text, include_done, *, calendar=None, skip_unplanned=False):
    query = select(
        tasks.c.id, tasks.c.status, tasks.c.created_at, *CALENDAR_FIELDS,
    ).where(tasks.c.library_id == lid, AVAILABLE_TASK if include_done else OPEN_TASK)
    if include_done:
        query = query.add_columns(tasks.c.completed_at, tasks.c.previous_status)
    if calendar is not None:
        query = query.add_columns(tasks.c.task_type).where(calendar)
    if skip_unplanned:
        query = query.where(~UNPLANNED)
    if text:
        query = query.where(
            or_(
                tasks.c.title.contains(text, autoescape=True),
                tasks.c.description.contains(text, autoescape=True),
            )
        )
    for task in stream_dicts(conn, query):
        # Group and order as before completion. Filter and count by actual state.
        status = task["status"]
        completed = task.pop("completed_at", None)
        if completed:
            task["status"] = task["previous_status"]
        yield task, completed, status


def materialize(db, conn, lib, ids, clock):
    if not ids:
        return {}
    rows = (
        conn.execute(select(tasks).where(tasks.c.library_id == lib["id"], tasks.c.id.in_(ids)))
        .mappings()
        .all()
    )
    signed = links.signed_rows(db, conn, lib, rows)
    for task, item in zip(rows, signed):
        for name, value in dates.facts(task, clock).items():
            item[name] = value.isoformat() if isinstance(value, date) else value
    return {item["id"]: item for item in signed}


def today(db, conn, states="Doing,Todo", group=None, cursor=None, limit=10, summary=False, q=""):
    require(10 <= limit <= 50 and limit % 5 == 0, "INVALID_INPUT", "Check group size", 422)
    require(not cursor or group, "SEARCH_CHANGED", "Choose a group")
    states = list(
        dict.fromkeys(
            s.strip() for s in states.split(",") if s.strip() in ("Doing", "Todo", "Done")
        )
    )
    lib = db.identity(conn)
    current = dates.Clock.read(conn, lib)
    lid = lib["id"]
    text = q.strip()
    skip_unplanned = not text and group != "unplanned"
    incomplete = unplanned = 0
    if skip_unplanned:
        # Only unfinished totals are visible outside the unplanned page.
        pending = OPEN_TASK & UNPLANNED
        counts = listing.revision_query(lid).add_columns(
            func.count(case((pending, 1))),
            func.count(case((pending & tasks.c.status.in_(states), 1))),
        )
        version, incomplete, unplanned = conn.execute(counts).one()
        revision = str(version or 0)
    else:
        revision = listing.revision(conn, lid)
    secret = lan_scope.session_key(db.config.root)
    binding = [
        "actions/v1",
        lid,
        lib["epoch"],
        str(current.today),
        current.timezone,
        states,
        q,
        revision,
        limit,
    ]
    clock, last = resume(cursor, secret, current, [*binding, group])
    requested = [group] if group else MAIN
    size = 5 if summary else limit
    groups = {n: Page(size if n in requested else 0, last) for n in MAIN + REVIEW}
    groups["unplanned"].total = unplanned
    for t, completed, status in collect(
        conn, lid, text, "Done" in states, skip_unplanned=skip_unplanned
    ):
        incomplete += int(not completed)
        if status not in states:
            continue
        # 完成仅改变展示和计数，保留原分组及排序。旧逾期、错过和待重排不跨日累积。
        times = dates.bounds(t, clock.timezone)
        f = dates.facts(t, clock, times)
        earlier = completed and dates.day_key(completed, clock.timezone) != clock.today
        main = f["group"]
        if main and (not earlier or main != "overdue" or f["end_day"] == clock.today):
            groups[main].add_action(t, main, times, completed)
        if not earlier:
            for name in REVIEW:
                if f[name]:
                    groups[name].add_action(t, name, times, completed)

    remaining = {n: g.total - g.done for n, g in groups.items()}
    result = dict(
        **clock.public(),
        states=states,
        total=sum(remaining[name] for name in MAIN),
        done=sum(groups[name].done for name in MAIN),
        overdue=remaining["overdue"],
        list_revision=revision,
        library_id=lid,
        library_epoch=lib["epoch"],
        incomplete_tasks=incomplete,
        **{n: remaining[n] for n in REVIEW},
    )
    if summary:
        ids = [k[-1] for n in MAIN for k, _ in groups[n].entries][:5]
        rows = materialize(db, conn, lib, ids, clock)
        return dict(result, items=[rows[i] for i in ids])
    return dict(result, groups=pages(db, conn, lib, groups, secret, binding, clock))


def register(app):
    db = app.state.db

    @app.get("/api/v1/actions/today")
    def actions(
        request: Request,
        states: str = "Doing,Todo",
        group: Literal["overdue", "ending", "starting", "missed", "reschedule", "unplanned"]
        | None = None,
        cursor: str | None = None,
        limit: int = 10,
        q: str = "",
    ):
        with db.snapshot() as conn:
            return response(request, today(db, conn, states, group, cursor, limit, q=q))

    @app.get("/api/v1/dashboard/summary")
    def dashboard(request: Request, states: str = "Doing,Todo"):
        with db.snapshot() as conn:
            return response(request, today(db, conn, states, summary=True))
