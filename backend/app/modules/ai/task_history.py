"""Read-only comparison of the original task citation, including legacy snapshots."""
import re

from sqlalchemy import select

from app.core.errors import require
from app.modules.catalog.schema import closure, folders
from app.modules.notes.schema import notes
from app.modules.tasks.schema import tasks
from app.modules.search.service import scope_query
from . import sources
from .history import readable
from .schema import requests, citations

# Old citations have no separate state/plan columns. Parse after the exact title,
# leaving the description (including embedded field names and newlines) intact.
_FIELDS = re.compile(
    r"状态：(已完成|未完成)\n计划类型：([^\n]+)\n计划起始：([^\n]+)\n截止：([^\n]+)"
    r"\n最近修改：[^\n]+\n说明：(.*)", re.DOTALL
)


def _check(condition):
    require(condition, "SOURCES_CHANGED", "待办来源不可核对")


def compare(tx, request_id, old, *, card=False):
    """Return current row and content equivalence. Never grants write or dispatch."""
    task_id = old.get("id" if card else "source_id")
    _check(task_id and request_id)
    request = tx.conn.execute(select(requests).where(
        requests.c.id == request_id, readable(requests, tx.library),
        requests.c.kind == "question", requests.c.state == "completed"
    )).mappings().first()
    _check(request)
    scope = request["scope_json"]
    _check(scope.get("include_tasks") is True and
           ("task_ids" not in scope or task_id in scope["task_ids"]))
    matches = tx.conn.execute(select(citations).where(
        citations.c.request_id == request_id, citations.c.source_kind == "task",
        citations.c.source_id == task_id)).mappings().all()
    _check(len(matches) == 1)
    source = matches[0]
    _check(source["state"] == "active" and source["source_id"] == task_id and
           all(old.get(k) == source[k] for k in ("title", "excerpt", "source_revision", "content_hash")))
    if card:
        _check(source["evidence_id"] in (request["result_json"] or {}).get("citations", []))
    blocked = select(closure.c.descendant_id).join(
        folders, folders.c.id == closure.c.ancestor_id
    ).where(closure.c.library_id == tx.lid, folders.c.state != "active")
    allowed = tx.conn.scalars(scope_query(tx.conn, tx.lid, sources.note_scope(scope))
                              .where(notes.c.folder_id.not_in(blocked)).with_only_columns(notes.c.id))
    row = tx.conn.execute(sources.task_query(tx, scope, allowed).where(
        tasks.c.id == task_id)).mappings().first()
    revision = source["source_revision"]
    _check(row and row["id"] == task_id and 0 < revision <= row["revision"])
    prefix = "事项：" + source["title"] + "\n"
    text = source["excerpt"]
    fields = _FIELDS.fullmatch(text[len(prefix):]) if text.startswith(prefix) else None
    _check(fields)
    state, kind, start, due, description = fields.groups()
    original = dict(id=task_id, revision=revision, title=source["title"], description=description)
    full = sources.task_hash(original) == source["content_hash"]
    if not full:
        # For a truncated legacy excerpt only an exact match to the original
        # full-description digest proves equality. Never invent the unseen suffix.
        _check(len(description) == 2000 and row["description"].startswith(description)
               and sources.task_hash({**original, "description": row["description"]}) == source["content_hash"])
    same = (
        row["title"] == source["title"] and (not full or row["description"] == description)
        and state == ("已完成" if row["completed_at"] else "未完成")
        and kind == row["plan_kind"] and start == str(row["plan_start"] or "未安排")
        and due == str(row["due_date"] or "未设置")
    )
    return row, same
