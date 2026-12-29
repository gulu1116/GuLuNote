"""Confirmed project/study cards and source watches; no model calls in read paths."""

from datetime import timedelta, timezone
from itertools import batched
from zoneinfo import ZoneInfo
from sqlalchemy import select, update
from app.core.errors import require, Problem
from app.core.types import uid, now, iso, digest, canonical
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as note_table
from app.modules.search.service import scope_query
from app.modules.tasks.schema import tasks
from . import knowledge_sources, sources
from .history import readable
from .schema import knowledge_cards as cards, collections


def project_context(tx, row, cache):
    """Resolve the current membership and task list once per scope in this read."""
    scope = row["scope_json"]
    collection = row["payload_json"].get("scope_ref", {}).get("collection")
    key = canonical(["collection", collection] if collection else scope)
    if key in cache:
        return cache[key]

    filters = None
    try:
        if collection:
            from .collections import query

            filters = tx.conn.scalar(select(collections.c.filters_json).where(
                collections.c.id == collection, collections.c.library_id == tx.lid
            ))
            require(filters is not None, "NOT_FOUND", "原合集已删除，请重新选择范围", 404)
            ids = tx.conn.scalars(query(tx.conn, tx.lid, filters)).all()
            scope = {"kind": "selected_notes", "note_ids": ids, "include_tasks": True}
        ids = scope_ids(tx, scope)
        task_rows = sources.task_query(tx, scope, ids).with_only_columns(
            tasks.c.id, tasks.c.title, tasks.c.completed_at
        )
        current = [
            {"id": t.id, "title": t.title, "done": bool(t.completed_at)}
            for t in tx.conn.execute(task_rows.limit(100))
        ]
        result = len(ids), digest(sorted(ids)), current
    except Problem:
        result = None
    # Relative day filters depend on the clock as well as the database snapshot.
    if not filters or not filters.get("days"):
        cache[key] = result
    return result


def scope_ids(tx, scope):
    query = scope_query(tx.conn, tx.lid, sources.note_scope(scope))
    return tx.conn.scalars(query.with_only_columns(note_table.c.id)).all()


def get(tx, id):
    row = (
        tx.conn.execute(select(cards).where(cards.c.id == id, readable(cards, tx.library)))
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "卡片不存在", 404)
    return row


def local_today(tx):
    zone = ZoneInfo(notes.setting(tx.conn, tx.lid, "timezone", tx.library["timezone"]))
    return now().replace(tzinfo=timezone.utc).astimezone(zone).date()


def missing_title(kind, title):
    return "来源不可用的回顾卡" if kind == "study" else title


def matches(tx, query, term):
    # Stream the searchable fields only. Keep Python casefold and the original sort order.
    c = cards.c
    fields = query.with_only_columns(
        c.id, c.kind, c.title, c.body, c.payload_json["user_notes"], c.payload_json["source_deleted"]
    )
    candidates = {}
    with tx.conn.execute(fields.execution_options(yield_per=32)) as rows:
        for id, kind, title, body, personal, deleted in rows:
            own = term in (personal or "").casefold()
            hidden = own or term in missing_title(kind, title).casefold()
            shown = hidden if deleted else own or term in title.casefold() or term in body.casefold()
            if shown or hidden:
                # None matches either way. Otherwise the source status decides membership.
                candidates[id] = None if shown and hidden else hidden

    proofs = query.with_only_columns(c.id, c.request_id, c.sources_json)
    for group in batched(candidates, 128):
        uncertain = [id for id in group if candidates[id] is not None]
        inspected = {}
        if uncertain:
            checks = []
            for id, request, evidence in tx.conn.execute(proofs.where(c.id.in_(uncertain))):
                inspected[id] = evidence
                checks.append((request, evidence))
            knowledge_sources.inspect_groups(tx, checks)
        for id in group:
            if candidates[id] is None:
                yield id, None
            elif unavailable(inspected[id]) == candidates[id]:
                yield id, inspected[id]


def page(tx, query, term, offset, limit):
    checked = {}
    if term:
        more = False
        for index, (id, proof) in enumerate(matches(tx, query, term)):
            if index < offset:
                continue
            if len(checked) == limit:
                more = True
                break
            checked[id] = proof
        rows = tx.conn.execute(query.where(cards.c.id.in_(checked))).mappings() if checked else ()
    else:
        page_rows = tx.conn.execute(query.offset(offset).limit(limit + 1)).mappings().all()
        rows, more = page_rows[:limit], len(page_rows) > limit
    return {"items": details(tx, rows, checked), "next_offset": offset + limit if more else None}


def details(tx, rows, checked=None):
    # Fresh JSON from a read-only result. Reuse current proofs checked during search.
    rows = [dict(r) for r in rows]
    groups = []
    for row in rows:
        evidence = checked.get(row["id"]) if checked else None
        if evidence is not None:
            row["sources_json"] = evidence
        else:
            groups.append((row["request_id"], row["sources_json"]))
        for h in row["payload_json"].get("history", []):
            groups.append((h.get("request_id"), h["sources"]))
    knowledge_sources.inspect_groups(tx, groups)
    projects = {}
    return [_detail(tx, row, projects) for row in rows]


def unavailable(evidence):
    return any(s["status"] == "missing" for s in evidence)


def _detail(tx, row, projects):
    evidence = row["sources_json"]
    missing = bool(row["payload_json"].get("source_deleted")) or unavailable(evidence)
    changed = any(e["status"] == "changed" for e in evidence)
    payload = dict(row["payload_json"])
    history = payload.pop("history", [])
    if missing:
        payload = {
            k: v
            for k, v in payload.items()
            if k in {"user_notes", "paused", "due_date", "interval", "scope_ref"}
        }
    data = {k: row[k] for k in ["id", "kind", "title", "note_id", "request_id", "scope_json"]}
    if missing:
        data["title"] = missing_title(row["kind"], row["title"])
    data.update(
        body="" if missing else row["body"],
        payload=payload,
        sources=evidence,
        state="missing" if missing else "changed" if changed else "current",
        revision=str(row["revision"]),
        updated_at=iso(row["updated_at"]),
        tasks=[],
        history=[
            dict(revision=h["revision"], updated_at=h["updated_at"],
                 body="" if unavailable(h["sources"]) else h["body"], sources=h["sources"])
            for h in history
        ],
    )
    if row["kind"] == "project":
        context = project_context(tx, row, projects)
        if context is None:
            data["scope_warning"] = "原资料范围不可用，请重新选择后更新"
        else:
            data["scope_count"], signature, data["tasks"] = context
            expected = payload.get("scope_signature")
            data["scope_changed"] = bool(expected and expected != signature)
        if data["state"] == "current" and (context is None or data["scope_changed"]):
            data["state"] = "changed"
    return data


def confirm(tx, cmd):
    request, evidence = sources.confirmed(tx, cmd.request_id)
    payload = (
        tx.conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == request["job_id"])) or {}
    )
    require(payload.get("workflow") == cmd.kind, "INVALID_INPUT", "生成结果与卡片类型不符", 422)
    snapshots = knowledge_sources.snapshot(tx, evidence)
    result = request["result_json"]
    items = result["cards"] if cmd.kind == "study" else [{"answer": result["answer"]}]
    ids = []
    for i, item in enumerate(items):
        slot = str(i)
        existing = tx.conn.execute(
            select(cards.c.id).where(
                cards.c.library_id == tx.lid,
                cards.c.epoch == tx.epoch,
                cards.c.request_id == request["id"],
                cards.c.slot == slot,
            )
        ).scalar()
        if existing:
            ids.append(existing)
            continue
        old = get(tx, cmd.card_id) if cmd.card_id else None
        require(
            not old or (old["kind"] == cmd.kind and old["revision"] == int(cmd.expected_revision)),
            "REVISION_CONFLICT",
            "卡片已变化，请重新打开",
        )
        id = old["id"] if old else uid()
        data = dict(old["payload_json"]) if old else {}
        if old:
            data["history"] = (
                [
                    {
                        "revision": str(old["revision"]),
                        "updated_at": iso(old["updated_at"]),
                        "body": old["body"],
                        "sources": old["sources_json"],
                        "request_id": old["request_id"],
                    }
                ]
                + data.get("history", [])
            )[:10]
        data.update(scope_ref=cmd.scope_ref)
        data.pop("source_deleted", None)
        if cmd.kind == "project":
            members = scope_ids(tx, request["scope_json"])
            data.update(scope_signature=digest(sorted(members)), scope_count=len(members))
        if cmd.kind == "study":
            data.update(
                question=item["question"],
                answer=item["answer"],
                quote=item["quote"],
                due_date=local_today(tx).isoformat(),
                interval=0,
                paused=False,
            )
        values = dict(
            epoch=tx.epoch,
            kind=cmd.kind,
            title=(item.get("question") if cmd.kind == "study" else cmd.title).strip()
            or "项目接续卡",
            body=item["answer"],
            request_id=request["id"],
            slot=slot,
            sources_json=snapshots,
            scope_json=request["scope_json"],
            payload_json=data,
            revision=old["revision"] + 1 if old else 1,
            updated_at=now(),
        )
        tx.conn.execute(
            update(cards).where(cards.c.id == id).values(**values)
            if old
            else cards.insert().values(id=id, library_id=tx.lid, created_at=now(), **values)
        )
        ids.append(id)
    return {"ids": ids}


def watch_summary(tx, request, evidence, note_id, title):
    tx.conn.execute(
        cards.insert().values(
            id=uid(),
            library_id=tx.lid,
            epoch=tx.epoch,
            kind="summary",
            title=title,
            body="",
            request_id=request["id"],
            slot="summary",
            note_id=note_id,
            sources_json=knowledge_sources.snapshot(tx, evidence),
            scope_json=request["scope_json"],
            payload_json={},
            revision=1,
            created_at=now(),
            updated_at=now(),
        )
    )


def update_card(tx, id, cmd):
    row = get(tx, id)
    require(
        row["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "卡片已变化，请重新打开"
    )
    payload = dict(row["payload_json"])
    if cmd.user_notes is not None:
        payload["user_notes"] = cmd.user_notes
    if cmd.paused is not None:
        payload["paused"] = cmd.paused
    if cmd.question is not None:
        payload["question"] = cmd.question
    body = row["body"]
    if cmd.answer is not None:
        payload.update(answer=cmd.answer, manually_edited=True)
        body = cmd.answer
    if cmd.review:
        state = knowledge_sources.inspect(tx, row["sources_json"], row["request_id"])
        require(
            row["kind"] == "study"
            and not payload.get("paused")
            and not payload.get("source_deleted")
            and all(s["status"] == "current" for s in state),
            "SOURCES_CHANGED",
            "来源变化或卡片已暂停，请先复核再回顾",
        )
        interval = min(int(payload.get("interval", 0)) + 1, 4) if cmd.review == "remembered" else 0
        payload.update(
            interval=interval,
            due_date=(local_today(tx) + timedelta(days=[1, 3, 7, 14, 30][interval])).isoformat(),
        )
    tx.conn.execute(
        update(cards)
        .where(cards.c.id == id)
        .values(
            payload_json=payload,
            body=body,
            title=(
                cmd.question
                if cmd.question is not None and row["kind"] == "study"
                else row["title"]
            ),
            revision=row["revision"] + 1,
            updated_at=now(),
        )
    )
    return {"id": id, "revision": str(row["revision"] + 1)}
