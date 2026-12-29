"""行动清单在同一只读快照分组、排序、计数。只为当前窗口装载说明和签名。"""

import base64
from bisect import insort
from datetime import datetime
import hmac
import json
from typing import Literal

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, or_

from app.core.errors import require
from app.core.types import canonical, digest
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.http import response
from . import dates, links, listing
from .schema import tasks

MAIN = ("overdue", "ending", "starting")
REVIEW = ("missed", "reschedule", "unplanned")
COLUMNS = (
    "id",
    "status",
    "previous_status",
    "completed_at",
    "task_type",
    "plan_kind",
    "plan_start",
    "start_utc",
    "end_utc",
    "start_date",
    "due_date",
    "created_at",
)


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
    """Count the full group, retaining only the first page of keys after the cursor."""

    def __init__(self, limit, last):
        self.limit, self.last = limit, last
        self.total = self.done = 0
        self.keys = []
        self.more = False

    def add(self, key, completed):
        self.total += 1
        self.done += bool(completed)
        if not self.limit or (self.last and key <= self.last):
            return
        if len(self.keys) == self.limit:
            self.more = True
            if key >= self.keys[-1]:
                return
            self.keys.pop()
        insort(self.keys, key)


def pages(groups, names, secret, binding, clock):
    result, ids = {}, set()
    for name in names:
        group = groups[name]
        items = [key[-1] for key in group.keys]
        ids.update(items)
        more = token(secret, [*binding, name], clock, group.keys[-1]) if group.more else None
        result[name] = dict(items=items, total=group.total, done=group.done, next_cursor=more)
    return result, ids


def sort_key(t, group, times):
    start, end = times
    if group in ("ending", "overdue"):
        moment = int((end - datetime(1970, 1, 1)).total_seconds())
        order = [-moment if group == "overdue" else moment, -int(bool(t["due_date"]))]
    else:
        order = [int(not t["start_utc"]), str(start or t["plan_start"] or "")]
    return [
        *order,
        int((t["previous_status"] if t["completed_at"] else t["status"]) != "Doing"),
        t["created_at"].isoformat(),
        t["id"],
    ]


def collect(conn, lid, text="", include_done=False):
    query = select(*(tasks.c[k] for k in COLUMNS)).where(
        tasks.c.library_id == lid,
        tasks.c.promoted_project_id.is_(None),
        tasks.c.cancelled_at.is_(None),
        tasks.c.trashed_at.is_(None),
    )
    if not include_done:
        query = query.where(tasks.c.completed_at.is_(None))
    if text:
        query = query.where(
            or_(
                tasks.c.title.contains(text, autoescape=True),
                tasks.c.description.contains(text, autoescape=True),
            )
        )
    with conn.execute(query.execution_options(yield_per=128)) as stream:
        yield from stream.mappings()


def materialize(db, conn, lib, ids, clock):
    if not ids:
        return {}
    rows = (
        conn.execute(select(tasks).where(tasks.c.library_id == lib["id"], tasks.c.id.in_(ids)))
        .mappings()
        .all()
    )
    signed = links.signed_rows(db, conn, lib, rows)
    return {
        t["id"]: dict(item, **jsonable_encoder(dates.facts(t, clock)))
        for t, item in zip(rows, signed)
    }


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
    revision = listing.revision(conn, lid)
    secret = lan_scope.scoped(session_secret(db.config.root), lan_scope.opening.get())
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
    incomplete = 0
    for t in collect(conn, lid, q.strip(), include_done="Done" in states):
        completed = t["completed_at"]
        incomplete += int(not completed)
        if t["status"] not in states:
            continue
        # 完成仅改变展示和计数，保留原分组及排序。旧逾期、错过和待重排不跨日累积。
        times = dates.bounds(t, clock.timezone)
        f = dates.facts(dict(t, completed_at=None) if completed else t, clock, times)
        earlier = completed and dates.day_key(completed, clock.timezone) != clock.today
        main = f["group"]
        if main and (not earlier or main != "overdue" or f["end_day"] == clock.today):
            groups[main].add(sort_key(t, main, times), completed)
        if not earlier:
            for name in REVIEW:
                if f[name]:
                    groups[name].add(sort_key(t, name, times), completed)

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
        ids = [k[-1] for n in MAIN for k in groups[n].keys][:5]
        rows = materialize(db, conn, lib, ids, clock)
        return dict(result, items=[rows[i] for i in ids])
    selected, ids = pages(groups, requested, secret, binding, clock)
    rows = materialize(db, conn, lib, ids, clock)
    for page in selected.values():
        page["items"] = [rows[i] for i in page["items"]]
    return dict(result, groups=selected)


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
