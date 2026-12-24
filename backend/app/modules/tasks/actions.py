"""行动清单在同一只读快照分组、排序、计数。只为当前窗口装载说明和签名。"""

import base64
from datetime import datetime
import hmac
import json
from typing import Literal

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select, or_

from app.core.errors import require
from app.core.types import canonical, digest
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.main import response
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


def sort_key(t, group, clock):
    start, end = dates.bounds(t, clock.timezone)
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
    return conn.execute(query).mappings()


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
    revision = str(
        conn.scalar(select(func.sum(tasks.c.revision)).where(tasks.c.library_id == lid)) or 0
    )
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
    groups = {name: [] for name in MAIN + REVIEW}
    incomplete = 0
    done = set()
    for t in collect(conn, lid, q.strip(), include_done="Done" in states):
        completed = t["completed_at"]
        incomplete += int(not completed)
        if t["status"] not in states:
            continue
        # 完成仅改变展示和计数，保留原分组及排序。旧逾期、错过和待重排不跨日累积。
        f = dates.facts(dict(t, completed_at=None) if completed else t, clock)
        if completed:
            done.add(t["id"])
            if dates.day_key(completed, clock.timezone) != clock.today:
                if f["group"] and (f["group"] != "overdue" or f["end_day"] == clock.today):
                    groups[f["group"]].append(sort_key(t, f["group"], clock))
                continue
        if f["group"]:
            groups[f["group"]].append(sort_key(t, f["group"], clock))
        for name in REVIEW:
            if f[name]:
                groups[name].append(sort_key(t, name, clock))

    finished = {n: sum(k[-1] in done for k in rows) for n, rows in groups.items()}
    remaining = {n: len(rows) - finished[n] for n, rows in groups.items()}
    result = dict(
        **clock.public(),
        states=states,
        total=sum(remaining[name] for name in MAIN),
        done=sum(finished[name] for name in MAIN),
        overdue=remaining["overdue"],
        list_revision=revision,
        library_id=lid,
        library_epoch=lib["epoch"],
        incomplete_tasks=incomplete,
        **{n: remaining[n] for n in REVIEW},
    )
    if summary:
        ids = [k[-1] for n in MAIN for k in sorted(groups[n])[:5]][:5]
        rows = materialize(db, conn, lib, ids, clock)
        return dict(result, items=[rows[i] for i in ids])
    pages = {}
    ids = set()
    for name in [group] if group else MAIN:
        keys = sorted(k for k in groups[name] if not last or k > last)
        window = [k[-1] for k in keys[:limit]]
        ids.update(window)
        more = (
            token(secret, [*binding, name], clock, keys[limit - 1]) if len(keys) > limit else None
        )
        pages[name] = dict(
            items=window, total=len(groups[name]), done=finished[name], next_cursor=more
        )
    rows = materialize(db, conn, lib, ids, clock)
    for page in pages.values():
        page["items"] = [rows[i] for i in page["items"]]
    return dict(result, groups=pages)


def register(app):
    from . import planning

    planning.register(app)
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
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            return response(request, today(db, conn, states, group, cursor, limit, q=q))

    @app.get("/api/v1/dashboard/summary")
    def dashboard(request: Request, states: str = "Doing,Todo"):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            return response(request, today(db, conn, states, summary=True))
