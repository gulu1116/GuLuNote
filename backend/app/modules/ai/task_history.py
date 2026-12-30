"""Read-only comparison of the original task citation, including legacy snapshots."""
import re
from collections import defaultdict

from app.core.errors import Problem, require
from app.core.types import canonical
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


def _unique(request, evidence, card):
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
    cited = (request["cited"] or []) if card else None
    return {id: rows[0] for id, rows in matches.items()
            if len(rows) == 1 and rows[0]["state"] == "active"
            and sources.task_list_allows(scope, id)
            and (not card or rows[0]["evidence_id"] in cited)}


def resolve(tx, requests, evidence, *, card=False):
    """Share current rows only. Each readable request keeps its own citation and scope."""
    groups = {}
    for rid, request in requests.items():
        if unique := _unique(request, evidence[rid], card):
            scope = request["scope_json"]
            _, members = groups.setdefault(canonical(scope), (scope, []))
            members.append((rid, unique))

    def fetch(query, claims):
        c = tasks.c
        query = query.with_only_columns(c.id, c.revision, c.title, c.description, c.completed_at,
                                        c.plan_kind, c.plan_start, c.due_date)
        query = query.where(c.id.in_(claims)).execution_options(yield_per=1)
        with tx.conn.execute(query) as rows:
            for row in rows.mappings():
                for rid, source in claims[row["id"]]:
                    try:
                        same = _same(source, row, requests[rid]["scope_json"].get("include_global"))
                    except Problem:
                        continue
                    yield rid, source, None if same else row

    direct = defaultdict(list)
    for scope, group in groups.values():
        try:
            allowed = sources.eligible(tx, scope).with_only_columns(notes.c.id)
        except Problem:
            continue
        # Exact selections were intersected in _unique. Linked tasks still need that scope's notes.
        linked = sources.requires_task_link(scope)
        claims = defaultdict(list) if linked else direct
        for rid, unique in group:
            for id, source in unique.items():
                claims[id].append((rid, source))
        if linked:
            yield from fetch(sources.task_query(tx, scope, allowed), claims)
    if direct:
        yield from fetch(sources.current_tasks(tx), direct)


def card_change(resolved, request_id, snapshot):
    key = request_id, snapshot.get("id")
    _check(request_id and key in resolved)
    source, change = resolved[key]
    _check(all(snapshot.get(k) == source[k] for k in ("title", "excerpt", "source_revision", "content_hash")))
    return change


def _same(source, row, global_scope):
    """Compare content only, never authorize a write or dispatch."""
    revision = source["source_revision"]
    _check(0 < revision <= row["revision"])
    if global_scope:
        return sources.task_hash(row) == source["content_hash"]
    prefix = "事项：" + source["title"] + "\n"
    text = source["excerpt"]
    fields = _FIELDS.fullmatch(text[len(prefix):]) if text.startswith(prefix) else None
    _check(fields)
    state, kind, start, due, description = fields.groups()
    original = dict(id=row["id"], revision=revision, title=source["title"], description=description)
    full = sources.task_hash(original) == source["content_hash"]
    if not full:
        # For a truncated legacy excerpt only an exact match to the original
        # full-description digest proves equality. Never invent the unseen suffix.
        _check(len(description) == 2000 and row["description"].startswith(description)
               and sources.task_hash({**original, "description": row["description"]}) == source["content_hash"])
    return (
        row["title"] == source["title"] and (not full or row["description"] == description)
        and state == ("已完成" if row["completed_at"] else "未完成")
        and kind == row["plan_kind"] and start == str(row["plan_start"] or "未安排")
        and due == str(row["due_date"] or "未设置")
    )
