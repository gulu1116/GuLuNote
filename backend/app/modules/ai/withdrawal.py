"""Redact generated output when its original source has been deleted."""

from sqlalchemy import delete, func, select, update

from app.infrastructure.schema import id_key, jobs
from app.modules.assets.schema import assets
from .schema import analyses, batches, citations, documents, events, knowledge_cards as cards, operations, requests


def forget(tx, kind, ids):
    """Withdraw generated text but retain user notes and the original per-source revision steps."""
    order = {id: i for i, id in enumerate(ids)}

    def key(source):
        if kind == "note":
            return source.get("note_id")
        if source.get("kind") == kind:
            return source.get("id")

    for card in tx.conn.execute(select(
        cards.c.id, cards.c.note_id, cards.c.kind, cards.c.sources_json, cards.c.payload_json, cards.c.revision
    ).where(cards.c.library_id == tx.lid)):
        current = {key(s) for s in card.sources_json} & order.keys()
        if kind == "note" and card.note_id in order:
            current.add(card.note_id)
        payload = card.payload_json
        history, changed = [], current.copy()
        for entry in payload.get("history", []):
            removed = {key(s) for s in entry["sources"]} & order.keys()
            if removed:
                # A shared snapshot used to disappear on the first matching deletion.
                changed.add(min(removed, key=order.get))
            else:
                history.append(entry)
        if not changed:
            continue
        values = {}
        if current:
            values["body"] = ""
            values["sources_json"] = [
                {**s, "excerpt": "", "title": "来源已删除", "path": []} if key(s) in order else s
                for s in card.sources_json
            ]
            if card.kind == "study":
                values["title"] = "来源不可用的回顾卡"
            payload = {k: v for k, v in payload.items()
                       if k in {"user_notes", "paused", "due_date", "interval", "scope_ref"}}
            payload["source_deleted"] = True
        tx.conn.execute(update(cards).where(cards.c.id == card.id).values(
            **values, revision=card.revision + len(changed), payload_json={**payload, "history": history}))


def invalidate(tx, kind, ids):
    if kind == "pdf":
        tx.conn.execute(delete(documents).where(documents.c.asset_id.in_(ids)))
    forget(tx, kind, ids)
    # Note deletion also withdraws citations of an attached PDF.
    affected = (citations.c.note_id.in_(ids) if kind == "note" else
                (citations.c.source_kind == kind) & citations.c.source_id.in_(ids))
    affected_requests = select(citations.c.request_id).where(affected)
    if tx.conn.scalar(affected_requests.limit(1)) is None:
        return
    by_request = requests.c.id.in_(affected_requests)
    tx.conn.execute(update(jobs).where(jobs.c.id.in_(
        select(requests.c.job_id).where(by_request)
    )).values(payload_json=func.json_remove(
        jobs.c.payload_json, "$.selection", "$.apply_origin", "$.frozen", "$.context_summary")))
    tx.conn.execute(update(requests).where(by_request).values(state="sources_deleted", result_json=None))
    tx.conn.execute(delete(events).where(events.c.request_id.in_(affected_requests)))
    tx.conn.execute(update(citations).where(affected).values(state="deleted", excerpt="", title="", path_json=[]))


def delete_notes(tx, ids):
    tx.conn.execute(delete(documents).where(
        documents.c.asset_id.in_(select(assets.c.id).where(assets.c.owner_note_id.in_(ids)))))
    invalidate(tx, "note", ids)
    tx.conn.execute(delete(operations).where(operations.c.note_id.in_(ids)))
    selected = set(map(id_key, ids))
    for bid, items in tx.conn.execute(select(batches.c.id, batches.c.items_json)
                                      .where(batches.c.library_id == tx.lid)):
        if any(id_key(item["note_id"]) in selected for item in items):
            tx.conn.execute(update(batches).where(batches.c.id == bid).values(items_json=[
                {**item, "title": "已删除笔记"} if id_key(item["note_id"]) in selected else item
                for item in items
            ]))
    tx.conn.execute(delete(analyses).where(analyses.c.note_id.in_(ids)))
