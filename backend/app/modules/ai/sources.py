"""Source access and revision checks shared by answers, tools and confirmed actions."""

from sqlalchemy import select, update, delete
from app.core.errors import require
from app.core.types import digest
from app.modules.search.service import scope_query
from app.modules.assets.queries import linked_note_asset
from app.modules.assets.schema import assets, refs
from app.modules.tasks.schema import tasks, task_links
from app.modules.notes.schema import notes
from .schema import requests, citations

SOURCE_LIMIT = 8
EXTRA_FIELDS = {"include_global", "pdf_asset_ids", "pdf_pages", "include_tasks", "task_ids", "collection_id"}


def valid_ids(ids, limit=4):
    return (isinstance(ids, list) and len(ids) <= limit and all(isinstance(i, str) for i in ids)
            and len(set(ids)) == len(ids))


def explicit_scope(scope):
    """An exact set, independent of note links. Empty note_ids means no notes."""
    if scope.get("kind") != "selected_objects":
        require("project_ids" not in scope, "INVALID_INPUT", "请逐项选择项目", 422)
        return False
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
    return True


def note_scope(scope):
    return {k: v for k, v in scope.items() if k not in EXTRA_FIELDS}


def eligible(tx, scope):
    from app.modules.catalog.queries import blocked_folders

    blocked = blocked_folders(tx.lid)
    if "include_global" in scope:
        require(scope["include_global"] is True and scope.get("kind") == "all"
                and set(scope) <= {"kind", "include_global", "include_archived"},
                "INVALID_INPUT", "全局依据不能与手选范围同时启用", 422)
    if explicit_scope(scope):
        ids = scope.get("note_ids", [])
        if not ids:
            return select(notes).where(False)
        scope = dict(kind="selected_notes", note_ids=ids, include_archived=scope.get("include_archived", False))
    return scope_query(tx.conn, tx.lid, note_scope(scope)).where(notes.c.folder_id.not_in(blocked))


def question_notes(tx, scope):
    """Freeze every member under the library lock, but stream bodies only if needed."""
    query = eligible(tx, scope)
    if scope["kind"] in {"selected_notes", "selected_objects"} and len(scope.get("note_ids", [])) <= SOURCE_LIMIT:
        # Small selections also cover single-note rewrites, which need an original for editing.
        members = {n["id"]: n for n in tx.conn.execute(query).mappings()}
        return members, members.values()

    c = notes.c
    summary = query.with_only_columns(c.id, c.folder_id, c.revision, c.content_hash, c.title)
    members = {n["id"]: n for n in tx.conn.execute(summary).mappings()}

    def bodies():
        content = query.with_only_columns(c.id, c.created_at, c.updated_at, c.markdown)
        with tx.conn.execute(content.execution_options(yield_per=32)) as rows:
            for n in rows.mappings():
                yield {**members[n["id"]], **n}

    return members, bodies() if members else ()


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


def task_query(tx, scope, allowed):
    query = select(tasks).where(tasks.c.library_id == tx.lid, tasks.c.trashed_at.is_(None),
                                tasks.c.promoted_project_id.is_(None))
    if scope["kind"] == "selected_objects":
        return query.where(tasks.c.id.in_(scope.get("task_ids", [])))
    if scope["kind"] != "all":
        query = query.where(
            tasks.c.id.in_(
                select(task_links.c.task_id).where(
                    task_links.c.note_id.in_(list(allowed)), task_links.c.is_broken.is_(False)
                )
            )
        )
    return query


def task_hash(task):
    return digest([task["id"], str(task["revision"]), task["title"], task["description"]])


def asset(tx, id):
    row = (
        tx.conn.execute(
            select(assets).where(
                assets.c.id == id,
                assets.c.library_id == tx.lid,
                linked_note_asset(refs.c.ref_owner_id == assets.c.owner_note_id),
            )
        )
        .mappings()
        .first()
    )
    require(row, "ASSET_DELETED", "PDF 已删除或不再属于当前资料", 410)
    return dict(row)


def source_hashes(tx, scope, evidence, *, members=None):
    # Linked tasks in a restricted scope may depend on any member, even an uncited one.
    ids = None
    if scope["kind"] == "all" or not any(e.get("source_kind") == "task" for e in evidence):
        ids = {e["note_id"] for e in evidence if e["note_id"]}
    if members is not None:
        selected = members if ids is None else ids
        return {nid: members[nid]["content_hash"] for nid in selected if nid in members}
    if scope["kind"] == "all" and not ids:
        return {}
    query = eligible(tx, scope).with_only_columns(notes.c.id, notes.c.content_hash)
    if ids is not None:
        query = query.where(notes.c.id.in_(ids))
    return dict(tx.conn.execute(query).all())


def validate(tx, request, evidence, *, allowed=None):
    scope = request["scope_json"]
    if allowed is None:
        allowed = source_hashes(tx, scope, evidence)
    for e in evidence:
        require(e["state"] == "active", "SOURCES_CHANGED", "来源已不可用")
        kind = e.get("source_kind", "note")
        if kind == "task":
            row = (
                tx.conn.execute(task_query(tx, scope, allowed).where(tasks.c.id == e["source_id"]))
                .mappings()
                .first()
            )
            valid = ((scope.get("include_global") or scope.get("include_tasks")) and row and task_hash(row) == e["content_hash"]
                     and ("task_ids" not in scope or row["id"] in scope["task_ids"]))
        elif kind == "project":
            from .materials import project_evidence
            valid = ((scope.get("include_global") or (scope["kind"] == "selected_objects"
                     and e["source_id"] in scope.get("project_ids", [])))
                     and project_evidence(tx, [e["source_id"]])[0]["content_hash"] == e["content_hash"])
        elif kind == "pdf":
            row = asset(tx, e["source_id"])
            valid = (
                row["id"] in scope.get("pdf_asset_ids", [])
                and row["owner_note_id"] == e["note_id"]
                and row["owner_note_id"] in allowed
                and row["sha256"] == e["content_hash"]
            )
        elif kind != "note":
            from . import global_extras
            valid = scope.get("include_global") and kind in global_extras.SOURCE_KINDS and global_extras.valid(tx, e)
        else:
            valid = e["note_id"] in allowed and allowed[e["note_id"]] == e["content_hash"]
        require(valid, "SOURCES_CHANGED", "来源内容或所选范围已变化，请重新核对")


def confirmed(tx, id):
    """Only current, completed results with live evidence may be applied."""
    request = tx.conn.execute(select(requests).where(
        requests.c.id == id, requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch
    )).mappings().first()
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
    # explicit_scope already enforces the stricter ID shape and count. task_query
    # also applies that exact selection instead of deriving it from linked notes.
    require((explicit or valid_ids(ids)) and bool(ids) == scope.get("include_tasks", False),
            "INVALID_INPUT", "请逐项选择最多四项任务并重新预览", 422)
    if not ids:
        return [], 0
    query = task_query(tx, scope, allowed)
    if not explicit:
        query = query.where(tasks.c.id.in_(ids))
    rows = tx.conn.execute(query.order_by(tasks.c.id)).mappings().all()
    require(len(rows) == len(ids), "SOURCES_CHANGED", "所选任务已变化")
    return [task_source(t) for t in rows], len(rows)


def task_source(t, limit=2000):
    return dict(
        note_id=None,
        source_kind="task",
        source_id=t["id"],
        source_revision=t["revision"],
        content_hash=task_hash(t),
        title=t["title"],
        path_json=["计划与待办"],
        metadata_json={"partial": len(t["description"]) > limit},
        anchor="",
        state="active",
        excerpt=f"事项：{t['title']}\n状态：{'已完成' if t['completed_at'] else '未完成'}\n计划类型：{t['plan_kind']}\n计划起始：{t['plan_start'] or '未安排'}\n截止：{t['due_date'] or '未设置'}\n最近修改：{t['updated_at']}\n说明：{t['description'][:limit]}",
    )


def invalidate(tx, kind, ids):
    from app.infrastructure.schema import jobs
    from .schema import events
    from .knowledge_sources import forget

    forget(tx, kind, ids)
    # Note deletion also withdraws citations of an attached PDF.
    affected = (citations.c.note_id.in_(ids) if kind == "note" else
                (citations.c.source_kind == kind) & citations.c.source_id.in_(ids))
    request_ids = set(tx.conn.scalars(select(citations.c.request_id).where(affected)))
    if not request_ids:
        return
    by_request = requests.c.id.in_(request_ids)
    for jid, payload in tx.conn.execute(select(jobs.c.id, jobs.c.payload_json).where(
        jobs.c.id.in_(select(requests.c.job_id).where(by_request))
    )):
        for key in ("selection", "apply_origin", "frozen", "context_summary"):
            payload.pop(key, None)
        tx.conn.execute(update(jobs).where(jobs.c.id == jid).values(payload_json=payload))

    tx.conn.execute(update(requests).where(by_request).values(state="sources_deleted", result_json=None))
    tx.conn.execute(delete(events).where(events.c.request_id.in_(request_ids)))
    tx.conn.execute(update(citations).where(affected).values(state="deleted", excerpt="", title="", path_json=[]))
