"""Task rows shared by edits, link projections and project relations."""

from sqlalchemy import select

from app.core.errors import require
from app.core.types import iso
from . import dates
from .schema import task_links, tasks


# Current tasks may be cancelled. Linking also excludes cancelled tasks.
CURRENT_TASK = tasks.c.trashed_at.is_(None) & tasks.c.promoted_project_id.is_(None)
AVAILABLE_TASK = CURRENT_TASK & tasks.c.cancelled_at.is_(None)
OPEN_TASK = AVAILABLE_TASK & tasks.c.completed_at.is_(None)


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
    query = select(*(columns or (tasks,))).where(tasks.c.id == id, tasks.c.library_id == lid)
    return require_task(conn.execute(query).mappings().first())


def require_task(row):
    require(row, "NOT_FOUND", "Task not found", 404)
    return row
