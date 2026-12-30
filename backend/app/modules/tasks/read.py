"""Task rows shared by edits, link projections and project relations."""

from datetime import timedelta

from sqlalchemy import and_, func, or_, select

from app.core.errors import require
from app.infrastructure.db import library_row
from app.core.types import iso
from . import dates
from .schema import task_links, tasks


# Current tasks may be cancelled. Linking also excludes cancelled tasks.
CURRENT_TASK = tasks.c.trashed_at.is_(None) & tasks.c.promoted_project_id.is_(None)
AVAILABLE_TASK = CURRENT_TASK & tasks.c.cancelled_at.is_(None)
OPEN_TASK = AVAILABLE_TASK & tasks.c.completed_at.is_(None)
_START = (tasks.c.start_date, tasks.c.start_utc)
_END = (tasks.c.due_date, tasks.c.end_utc)
CALENDAR_FIELDS = (tasks.c.plan_kind, tasks.c.plan_start, *_START, *_END)
UNPLANNED = and_(tasks.c.plan_kind == "none", *(field.is_(None) for field in _START + _END))


def calendar_candidates(window, view=None):
    if window.left.year <= 1000 or window.right.year >= 9999:
        return ~UNPLANNED
    # A civil midnight is less than one day from UTC. Round outwards for
    # offsets and inclusive due dates, then use Window.matches for exact bounds.
    first = func.coalesce(*_START, *_END)
    last = func.coalesce(*_END, *_START)
    pad = timedelta(days=1)
    if view == "future":
        # Future placement uses the local day of one endpoint.
        start, stop = window.start - pad, window.stop + pad
        timed = or_(first.between(start, stop), last.between(start, stop))
    else:
        timed = and_(first <= window.right.date() + pad, last >= window.left.date() - pad)
    # Goals outside the displayed range still contribute to rescheduling.
    candidates = or_(tasks.c.plan_kind != "none", timed)
    if view == "schedule":
        candidates &= or_(tasks.c.task_type == "schedule", tasks.c.plan_kind.in_(dates.GOALS))
    return candidates


def scan(conn, query, size):
    """Make one short-lived dict per row for repeated scheduling lookups."""
    with conn.execute(query.execution_options(yield_per=size)) as stream:
        keys = tuple(stream.keys())
        for row in stream:
            yield dict(zip(keys, row, strict=True))


def linked_note_ids(task_id):
    return select(task_links.c.note_id).where(
        task_links.c.task_id == task_id, task_links.c.is_broken.is_(False)
    )


def public(t):
    d = dict(t)
    d["revision"] = str(d["revision"])
    for k in ["created_at", "updated_at", "completed_at", "cancelled_at", "trashed_at", "start_utc", "end_utc"]:
        d[k] = iso(d[k])
    for k in ["plan_start", "due_date", "start_date"]:
        d[k] = d[k].isoformat() if d[k] else None
    d.update(dates.stamp(t))
    return d


def find(conn, lid, id, *columns):
    return require_task(library_row(conn, lid, tasks, id, columns=columns))


def require_task(row):
    require(row, "NOT_FOUND", "Task not found", 404)
    return row
