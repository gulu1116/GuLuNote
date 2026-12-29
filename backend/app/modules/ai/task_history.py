"""Read-only comparison of the original task citation, including legacy snapshots."""
import re
from collections import defaultdict

from app.core.errors import Problem, require
from app.modules.notes.schema import notes
from app.modules.tasks.schema import tasks
from . import sources

# Old citations have no separate state/plan columns. Parse after the exact title,
# leaving the description (including embedded field names and newlines) intact.
_FIELDS = re.compile(
    r"状态：(已完成|未完成)\n计划类型：([^\n]+)\n计划起始：([^\n]+)\n截止：([^\n]+)"
    r"\n最近修改：[^\n]+\n说明：(.*)", re.DOTALL
)


def _check(condition):
    require(condition, "SOURCES_CHANGED", "待办来源不可核对")


def resolve(tx, request, evidence, *, card=False):
    """Resolve unique task citations only within this readable request's original scope."""
    if request["kind"] != "question" or request["state"] != "completed":
        return {}
    scope = request["scope_json"]
    if scope.get("include_tasks") is not True and scope.get("include_global") is not True:
        return {}
    matches = defaultdict(list)
    for source in evidence:
        if source["source_kind"] == "task" and source["source_id"]:
            matches[source["source_id"]].append(source)
    cited = (request["result_json"] or {}).get("citations", []) if card else None
    unique = {id: rows[0] for id, rows in matches.items()
              if len(rows) == 1 and rows[0]["state"] == "active"
              and ("task_ids" not in scope or id in scope["task_ids"])
              and (not card or rows[0]["evidence_id"] in cited)}
    if not unique:
        return {}
    try:
        allowed = sources.eligible(tx, scope).with_only_columns(notes.c.id)
    except Problem:
        return {}
    query = sources.task_query(tx, scope, allowed).where(tasks.c.id.in_(unique))
    return {row["id"]: (unique[row["id"]], row, scope.get("include_global"))
            for row in tx.conn.execute(query).mappings()}


def compare(resolved, task_id, snapshot=None):
    """Compare content only, never authorize a write or dispatch."""
    _check(task_id in resolved)
    source, row, global_scope = resolved[task_id]
    if snapshot is not None:
        _check(all(snapshot.get(k) == source[k] for k in ("title", "excerpt", "source_revision", "content_hash")))
    revision = source["source_revision"]
    _check(0 < revision <= row["revision"])
    if global_scope:
        return row, sources.task_hash(row) == source["content_hash"]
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
