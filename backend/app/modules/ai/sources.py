"""Source access and revision checks shared by answers, tools and confirmed actions."""

from sqlalchemy import select, update, delete
from app.core.errors import require
from app.core.types import digest
from app.modules.search.service import scope_query
from app.modules.assets.schema import assets, refs
from app.modules.tasks.schema import tasks, task_links

EXTRA_FIELDS = {"pdf_asset_ids", "include_tasks"}


def note_scope(scope):
    return {k: v for k, v in scope.items() if k not in EXTRA_FIELDS}


def canonical_scope(scope):
    value = dict(scope)
    value["include_archived"] = value.get("include_archived", False)
    if not value.get("include_tasks"):
        value.pop("include_tasks", None)
    if not value.get("pdf_asset_ids"):
        value.pop("pdf_asset_ids", None)
    for key in ["note_ids", "pdf_asset_ids"]:
        if isinstance(value.get(key), list):
            value[key] = sorted(value[key])
    return value


def task_query(tx, scope, allowed):
    query = select(tasks).where(tasks.c.library_id == tx.lid)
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
                assets.c.state == "ready",
                assets.c.id.in_(
                    select(refs.c.asset_id).where(
                        refs.c.ref_owner_id == assets.c.owner_note_id,
                        refs.c.ref_kind.in_(["current", "explicit", "pending_insert"])
                    )
                ),
            )
        )
        .mappings()
        .first()
    )
    require(row, "ASSET_DELETED", "PDF 已删除或不再属于当前资料", 410)
    return dict(row)


def validate(tx, request, evidence):
    scope = request["scope_json"]
    allowed = {
        n["id"]: n
        for n in tx.conn.execute(scope_query(tx.conn, tx.lid, note_scope(scope))).mappings()
    }
    for e in evidence:
        require(e["state"] == "active", "SOURCES_CHANGED", "来源已不可用")
        kind = e.get("source_kind", "note")
        if kind == "task":
            row = (
                tx.conn.execute(task_query(tx, scope, allowed).where(tasks.c.id == e["source_id"]))
                .mappings()
                .first()
            )
            valid = scope.get("include_tasks") and row and task_hash(row) == e["content_hash"]
        elif kind == "pdf":
            row = asset(tx, e["source_id"])
            valid = (
                row["id"] in scope.get("pdf_asset_ids", [])
                and row["owner_note_id"] == e["note_id"]
                and row["owner_note_id"] in allowed
                and row["sha256"] == e["content_hash"]
            )
        else:
            row = allowed.get(e["note_id"])
            valid = row and row["content_hash"] == e["content_hash"]
        require(valid, "SOURCES_CHANGED", "来源内容或所选范围已变化，请重新核对")
    return allowed


def task_evidence(tx, scope, allowed):
    require(type(scope.get("include_tasks", False)) is bool, "INVALID_INPUT", "待办范围无效", 422)
    if not scope.get("include_tasks"):
        return [], 0
    rows = list(
        tx.conn.execute(
            task_query(tx, scope, allowed).order_by(
                tasks.c.completed_at.is_not(None), tasks.c.updated_at.desc()
            )
        ).mappings()
    )
    evidence = []
    for t in rows[:4]:
        evidence.append(
            dict(
                note_id=None,
                source_kind="task",
                source_id=t["id"],
                source_revision=t["revision"],
                content_hash=task_hash(t),
                title=t["title"],
                path_json=["计划与待办"],
                anchor="",
                state="active",
                excerpt=f"事项：{t['title']}\n状态：{'已完成' if t['completed_at'] else '未完成'}\n计划类型：{t['plan_kind']}\n计划起始：{t['plan_start'] or '未安排'}\n截止：{t['due_date'] or '未设置'}\n最近修改：{t['updated_at']}\n说明：{t['description'][:2000]}",
            )
        )
    return evidence, len(rows)


def redact_jobs(tx, ids):
    from app.infrastructure.schema import jobs
    from .schema import requests

    for job in tx.conn.execute(select(jobs).where(jobs.c.id.in_(
        select(requests.c.job_id).where(requests.c.id.in_(ids))
    ))).mappings():
        payload = dict(job["payload_json"])
        payload.pop("selection", None)
        payload.pop("context_summary", None)
        tx.conn.execute(update(jobs).where(jobs.c.id == job["id"]).values(payload_json=payload))


def invalidate(tx, kind, id):
    from .schema import citations, requests, events
    from .knowledge_sources import forget

    forget(tx, id, kind)

    ids = list(
        tx.conn.execute(
            select(citations.c.request_id).where(
                citations.c.source_kind == kind, citations.c.source_id == id
            )
        ).scalars()
    )
    redact_jobs(tx, ids)
    tx.conn.execute(
        update(requests)
        .where(requests.c.id.in_(ids))
        .values(state="sources_deleted", result_json=None)
    )
    tx.conn.execute(delete(events).where(events.c.request_id.in_(ids)))
    tx.conn.execute(
        update(citations)
        .where(citations.c.source_kind == kind, citations.c.source_id == id)
        .values(state="deleted", excerpt="", title="", path_json=[])
    )
