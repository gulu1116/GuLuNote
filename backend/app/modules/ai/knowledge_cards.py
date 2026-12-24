"""Confirmed project/study cards and source watches; no model calls in read paths."""

from datetime import date, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from sqlalchemy import select, update
from app.core.errors import require, Problem
from app.core.types import uid, now, iso, digest
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as note_table
from app.modules.search.service import scope_query
from . import actions, knowledge_sources, sources
from .history import readable
from .schema import knowledge_cards as cards, collections


def project_scope(tx, row):
    """Resolve a saved collection again; its membership may have changed."""
    collection_id = row["payload_json"].get("scope_ref", {}).get("collection")
    if not collection_id:
        return row["scope_json"]
    from .collections import query

    collection = (
        tx.conn.execute(
            select(collections).where(
                collections.c.id == collection_id, collections.c.library_id == tx.lid
            )
        )
        .mappings()
        .first()
    )
    require(collection, "NOT_FOUND", "原合集已删除，请重新选择范围", 404)
    ids = list(tx.conn.execute(query(tx.conn, tx.lid, collection["filters_json"])).scalars())
    return {"kind": "selected_notes", "note_ids": ids, "include_tasks": True}


def get(tx, id):
    row = (
        tx.conn.execute(select(cards).where(cards.c.id == id, readable(cards, tx.library)))
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "卡片不存在", 404)
    return dict(row)


def local_today(tx):
    zone = ZoneInfo(notes.setting(tx.conn, tx.lid, "timezone", tx.library["timezone"]))
    return now().replace(tzinfo=timezone.utc).astimezone(zone).date()


def history_detail(tx, history):
    result = []
    for h in history:
        evidence = knowledge_sources.inspect(tx, h["sources"], h.get("request_id"))
        result.append(
            {
                "revision": h["revision"],
                "updated_at": h["updated_at"],
                "body": "" if any(s["status"] == "missing" for s in evidence) else h["body"],
                "sources": evidence,
            }
        )
    return result


def detail(conn, library, row):
    tx = SimpleNamespace(conn=conn, lid=library["id"], epoch=library["epoch"], library=library)
    evidence = knowledge_sources.inspect(tx, row["sources_json"], row["request_id"])
    missing = bool(row["payload_json"].get("source_deleted")) or any(
        e["status"] == "missing" for e in evidence
    )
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
    if missing and row["kind"] == "study":
        data["title"] = "来源不可用的回顾卡"
    data.update(
        body="" if missing else row["body"],
        payload=payload,
        sources=evidence,
        state="missing" if missing else "changed" if changed else "current",
        revision=str(row["revision"]),
        updated_at=iso(row["updated_at"]),
        tasks=[],
        history=history_detail(tx, history),
    )
    if row["kind"] == "project":
        try:
            scope = project_scope(tx, row)
            ids = list(
                conn.execute(
                    scope_query(conn, tx.lid, sources.note_scope(scope)).with_only_columns(
                        note_table.c.id
                    )
                ).scalars()
            )
            allowed = {id: None for id in ids}
            data["scope_count"] = len(ids)
            data["scope_changed"] = bool(
                payload.get("scope_signature") and payload["scope_signature"] != digest(sorted(ids))
            )
            if data["scope_changed"] and data["state"] == "current":
                data["state"] = "changed"
            task_rows = conn.execute(sources.task_query(tx, scope, allowed).limit(100)).mappings()
            data["tasks"] = [
                {"id": t["id"], "title": t["title"], "done": bool(t["completed_at"])}
                for t in task_rows
            ]
        except Problem:
            data["scope_warning"] = "原资料范围不可用，请重新选择后更新"
            if data["state"] == "current":
                data["state"] = "changed"
    return data


def confirm(tx, cmd):
    request, evidence = actions.request_sources(tx, cmd.request_id)
    payload = (
        tx.conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == request["job_id"])) or {}
    )
    require(payload.get("workflow") == cmd.kind, "INVALID_INPUT", "生成结果与卡片类型不符", 422)
    snapshots = knowledge_sources.snapshot(tx, evidence)
    require(snapshots, "INVALID_INPUT", "没有可保存的来源", 422)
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
            scope_ids = list(
                tx.conn.execute(
                    scope_query(
                        tx.conn, tx.lid, sources.note_scope(request["scope_json"])
                    ).with_only_columns(note_table.c.id)
                ).scalars()
            )
            data.update(scope_signature=digest(sorted(scope_ids)), scope_count=len(scope_ids))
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
