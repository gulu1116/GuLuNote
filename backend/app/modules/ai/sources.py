"""Source access and revision checks shared by answers, tools and confirmed actions."""

from sqlalchemy import case, false, select
from app.core.errors import require
from app.core.types import digest
from app.infrastructure.schema import id_key, jobs
from app.modules.notes.scope import scope_query, validate_scope
from app.modules.notes.read import get_many
from app.modules.assets.queries import linked_note_asset
from app.modules.assets.schema import assets, refs
from app.modules.captures.schema import period_bindings
from app.modules.tasks.read import CURRENT_TASK
from app.modules.tasks.schema import tasks, task_links
from app.modules.notes.schema import notes
from . import global_extras, materials
from .schema import requests, citations

SOURCE_LIMIT = 8
MEMBER_COLUMNS = (notes.c.id, notes.c.folder_id, notes.c.revision, notes.c.content_hash)
EXTRA_FIELDS = {"include_global", "pdf_asset_ids", "pdf_pages", "include_tasks", "task_ids", "collection_id"}


def valid_ids(ids, limit=4):
    return (isinstance(ids, list) and len(ids) <= limit and all(isinstance(i, str) for i in ids)
            and len(set(ids)) == len(ids))


def note_scope(scope):
    return {k: v for k, v in scope.items() if k not in EXTRA_FIELDS}


def note_selection(scope):
    if "include_global" in scope:
        require(scope["include_global"] is True and scope.get("kind") == "all"
                and set(scope) <= {"kind", "include_global", "include_archived"},
                "INVALID_INPUT", "全局依据不能与手选范围同时启用", 422)
    if scope.get("kind") != "selected_objects":
        require("project_ids" not in scope, "INVALID_INPUT", "请逐项选择项目", 422)
        return note_scope(scope)
    require(set(scope) <= {"kind", "note_ids", "task_ids", "project_ids",
                           "include_tasks", "include_archived"}
            and type(scope.get("include_archived", False)) is bool,
            "INVALID_INPUT", "请重新选择资料", 422)
    count = 0
    for key, limit in (("note_ids", SOURCE_LIMIT), ("task_ids", 4), ("project_ids", 4)):
        ids = scope.get(key, [])
        require(valid_ids(ids, limit) and all(len(i) == 36 for i in ids),
                "INVALID_INPUT", "资料选择无效", 422)
        count += len(ids)
    require(0 < count <= SOURCE_LIMIT, "INVALID_INPUT", "请逐项选择一至八份资料", 422)
    # Exact selections never acquire implicit notes through their task links.
    if not (ids := scope.get("note_ids")):
        return None
    return dict(kind="selected_notes", note_ids=ids, include_archived=scope.get("include_archived", False))


def eligible(tx, scope):
    selection = note_selection(scope)
    if selection is None:
        return select(notes).where(False)
    return scope_query(tx.conn, tx.lid, selection)


def member_headers(tx, query, *extra):
    summary = query.with_only_columns(*MEMBER_COLUMNS, *extra)
    return {n["id"]: n for n in tx.conn.execute(summary).mappings()}


def mark_links(query, key, links):
    """Match the union once. Multiple edges must never duplicate or reweight a source."""
    if not links:
        return query.add_columns(false().label("linked"))
    first, *others = links
    hits = (first.union(*others) if others else first.distinct()).subquery()
    target = hits.c.target_id
    return query.outerjoin(hits, target == key).add_columns(target.is_not(None).label("linked"))


def global_notes(tx, query, members, links):
    """Only retain the fields that bind every member after ranking, including excluded notes."""
    c, b = notes.c, period_bindings.c
    query = query.with_only_columns(
        *MEMBER_COLUMNS, c.title, c.created_at, c.updated_at, c.markdown,
        b.kind.label("period"), b.day_key.label("period_start"),
    ).outerjoin(period_bindings, (b.note_id == c.id) & (b.library_id == tx.lid))
    return _stream_members(tx, mark_links(query, c.id, links), members)


def _stream_members(tx, query, members):
    with tx.conn.execute(query.execution_options(yield_per=32)) as rows:
        for n in rows.mappings():
            members[n["id"]] = dict(
                folder_id=n["folder_id"], revision=n["revision"], content_hash=n["content_hash"]
            )
            yield n


def question_notes(tx, scope):
    """Only explicit sources, PDFs and task links need membership before ranking."""
    selection = note_selection(scope)
    if selection is None:
        return {}, None
    ids = selection.get("note_ids")
    if selection.get("kind") == "selected_notes" and isinstance(ids, list) and len(ids) <= SOURCE_LIMIT:
        # get_many checks deletions and the entire folder chain while reading the originals.
        validate_scope(selection)
        archives = selection.get("include_archived", True)
        members = {n["id"]: n for n in get_many(tx.conn, tx.lid, ids)
                   if archives or n["archived_at"] is None}
        return members, None

    query = scope_query(tx.conn, tx.lid, selection)
    if not (ids or scope.get("task_ids") or scope.get("pdf_asset_ids")):
        return {}, query
    members = member_headers(tx, query, notes.c.title)
    return members, query if members else None


def question_bodies(tx, members, query, since):
    if query is None:
        yield from (n for n in members.values() if since is None or n["updated_at"] >= since)
        return
    c = notes.c
    if not members:
        # Weekly reviews still sign the older members but don't need their Markdown.
        body = c.markdown if since is None else case((c.updated_at >= since, c.markdown)).label("markdown")
        content = query.with_only_columns(*MEMBER_COLUMNS, c.title, c.created_at, c.updated_at, body)
        for n in _stream_members(tx, content, members):
            if n["markdown"] is not None:
                yield n
        return
    content = query.with_only_columns(c.id, c.created_at, c.updated_at, c.markdown)
    if since is not None:
        content = content.where(c.updated_at >= since)
    with tx.conn.execute(content.execution_options(yield_per=32)) as rows:
        for n in rows.mappings():
            yield {**members[n["id"]], **n}


def trim_scope(scope):
    # Do not drop falsey inputs until task and PDF validation has run.
    for key in ("include_tasks", "pdf_asset_ids"):
        if not scope.get(key):
            scope.pop(key, None)


def canonical_scope(scope):
    value = dict(scope)
    value.setdefault("include_archived", False)
    trim_scope(value)
    for key in ["note_ids", "pdf_asset_ids", "task_ids", "project_ids"]:
        if isinstance(value.get(key), list):
            value[key] = sorted(value[key])
    return value


_TASK_HASH = tasks.c.id, tasks.c.revision, tasks.c.title, tasks.c.description
_TASKS = select(*_TASK_HASH, tasks.c.completed_at, tasks.c.plan_kind, tasks.c.plan_start,
                tasks.c.due_date).where(CURRENT_TASK)


def current_tasks(tx):
    return _TASKS.where(tasks.c.library_id == tx.lid)


def requires_task_link(scope):
    return scope["kind"] not in ("all", "selected_objects")


def task_list_allows(scope, id):
    # CHAR comparisons in SQL can match a padded ID. Keep explicit lists exact.
    return id in scope["task_ids"] if "task_ids" in scope else scope.get("kind") != "selected_objects"


def task_query(tx, scope, allowed):
    query = current_tasks(tx)
    if scope["kind"] == "selected_objects":
        return query.where(tasks.c.id.in_(scope.get("task_ids", [])))
    if requires_task_link(scope):
        query = query.where(
            tasks.c.id.in_(
                select(task_links.c.task_id).where(
                    task_links.c.note_id.in_(allowed), task_links.c.is_broken.is_(False)
                )
            )
        )
    return query


def task_hash(task):
    return digest([task["id"], str(task["revision"]), task["title"], task["description"]])


def asset_rows(tx, ids, query):
    """Return one projection per caller ID, deferring errors until the caller visits it."""
    if not ids:
        return {}
    rows = tx.conn.execute(query.where(
        assets.c.id.in_(ids),
        assets.c.library_id == tx.lid,
        linked_note_asset(refs.c.ref_owner_id == assets.c.owner_note_id),
    ))
    found = {row.id: row for row in rows}
    return {id: found.get(id_key(id)) for id in ids}


def require_asset(found):
    require(found, "ASSET_DELETED", "PDF 已删除或不再属于当前资料", 410)


def source_hashes(tx, scope, evidence):
    # Linked tasks in a restricted scope may depend on any member, even an uncited one.
    ids = None
    if scope["kind"] == "all" or not any(e.get("source_kind") == "task" for e in evidence):
        ids = {e["note_id"] for e in evidence if e["note_id"]}
    if scope["kind"] == "all" and not ids:
        return {}
    query = eligible(tx, scope).with_only_columns(notes.c.id, notes.c.content_hash)
    if ids is not None:
        query = query.where(notes.c.id.in_(ids))
    return dict(tx.conn.execute(query).all())


def validator(tx, request, evidence, allowed=None, valid_extra=None, *, current=None):
    """Bind the reads to this snapshot, leaving each citation's checks in their original order."""
    scope = request["scope_json"]
    if allowed is None:
        allowed = source_hashes(tx, scope, evidence)
    if scope.get("include_global") and valid_extra is None:
        valid_extra = global_extras.validator(tx, evidence)
    task_hashes = project = attachments = None
    # A non-global preview already loaded every explicitly selected object in this lock.
    # Global ranking returns a subset, so prior turns still need independent lookups there.
    if current is not None and not scope.get("include_global"):
        task_hashes = {e["source_id"]: e["content_hash"] for e in current if e["source_kind"] == "task"}
        project = {e["source_id"]: e for e in current if e["source_kind"] == "project"}.get
        attachments = {id_key(e["source_id"]): (e["note_id"], e["content_hash"])
                       for e in current if e["source_kind"] == "pdf"}

    def ids(kind):
        return {e["source_id"] for e in evidence if e.get("source_kind") == kind}

    def check(e):
        nonlocal task_hashes, project, attachments
        require(e["state"] == "active", "SOURCES_CHANGED", "来源已不可用")
        kind = e.get("source_kind", "note")
        if kind == "task":
            if task_hashes is None:
                c = tasks.c
                query = task_query(tx, scope, allowed).with_only_columns(*_TASK_HASH)
                rows = tx.conn.execute(query.where(c.id.in_(ids(kind)))).mappings()
                task_hashes = {t["id"]: task_hash(t) for t in rows}
            tid = e["source_id"]
            valid = ((scope.get("include_global") or scope.get("include_tasks")) and tid in task_hashes
                     and task_hashes[tid] == e["content_hash"] and task_list_allows(scope, tid))
        elif kind == "project":
            id = e["source_id"]
            valid = scope.get("include_global") or (scope["kind"] == "selected_objects"
                                                     and id in scope.get("project_ids", []))
            if valid:
                if project is None:
                    selected = ids(kind)
                    if not scope.get("include_global"):
                        selected.intersection_update(scope["project_ids"])
                    project = materials.project_lookup(tx, selected)
                row = project(id)
                valid = row is not None and row["content_hash"] == e["content_hash"]
        elif kind == "pdf":
            if attachments is None:
                a = assets.c
                rows = asset_rows(tx, ids(kind), select(a.id, a.owner_note_id, a.sha256))
                attachments = {r.id: (r.owner_note_id, r.sha256) for r in rows.values() if r}
            id = id_key(e["source_id"])
            require_asset(id in attachments)
            valid = (id in scope.get("pdf_asset_ids", []) and e["note_id"] in allowed
                     and attachments[id] == (e["note_id"], e["content_hash"]))
        elif kind != "note":
            valid = scope.get("include_global") and valid_extra(e)
        else:
            valid = e["note_id"] in allowed and allowed[e["note_id"]] == e["content_hash"]
        require(valid, "SOURCES_CHANGED", "来源内容或所选范围已变化，请重新核对")

    return check


def validate(tx, request, evidence):
    check = validator(tx, request, evidence)
    for e in evidence:
        check(e)


def confirmed(tx, id, *job_fields):
    """Load the requested job metadata with a current result, then verify its live evidence."""
    c = requests.c
    query = select(c.id, c.kind, c.state, c.scope_json, c.result_json).where(
        c.id == id, c.library_id == tx.lid, c.epoch == tx.epoch
    )
    if job_fields:
        # Missing metadata must not mask a failed result or a stale citation.
        query = query.outerjoin(jobs, jobs.c.id == c.job_id).add_columns(
            *(jobs.c.payload_json[key].label(key) for key in job_fields)
        )
    request = tx.conn.execute(query).mappings().first()
    require(request and request["state"] == "completed" and request["result_json"],
            "SOURCES_CHANGED", "此结果当前不可使用", 422)
    result = request["result_json"]
    evidence = tx.conn.execute(select(citations).where(citations.c.request_id == id)).mappings().all()
    if request["kind"] == "question":
        referenced = set(result.get("citations", []))
        evidence = [e for e in evidence if e["evidence_id"] in referenced]
    require(evidence and not result.get("no_evidence"), "NO_EVIDENCE", "没有可保存的资料依据", 422)
    validate(tx, request, evidence)
    return request, evidence


def task_evidence(tx, scope, allowed):
    require(type(scope.get("include_tasks", False)) is bool, "INVALID_INPUT", "待办范围无效", 422)
    ids = scope.get("task_ids", [])
    explicit = scope["kind"] == "selected_objects"
    # note_selection already enforces the stricter ID shape and count. task_query
    # also applies that exact selection instead of deriving it from linked notes.
    require((explicit or valid_ids(ids)) and bool(ids) == scope.get("include_tasks", False),
            "INVALID_INPUT", "请逐项选择最多四项任务并重新预览", 422)
    if not ids:
        return []
    query = task_query(tx, scope, allowed).add_columns(tasks.c.updated_at)
    if not explicit:
        query = query.where(tasks.c.id.in_(ids))
    rows = tx.conn.execute(query.order_by(tasks.c.id)).mappings().all()
    require(len(rows) == len(ids), "SOURCES_CHANGED", "所选任务已变化")
    return [task_source(t) for t in rows]


def task_source(t, *, excerpt=None, limit=2000):
    if excerpt is None:
        excerpt = (
            f"事项：{t['title']}\n状态：{'已完成' if t['completed_at'] else '未完成'}"
            f"\n计划类型：{t['plan_kind']}\n计划起始：{t['plan_start'] or '未安排'}"
            f"\n截止：{t['due_date'] or '未设置'}\n最近修改：{t['updated_at']}\n说明：{t['description'][:limit]}"
        )
    return materials.object_source(t, "task", "计划与待办", excerpt,
                                   {"partial": len(t["description"]) > limit}, task_hash(t))
