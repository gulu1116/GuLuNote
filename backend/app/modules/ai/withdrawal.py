"""Redact generated output when its original source has been deleted."""

from collections import defaultdict
from itertools import batched

from sqlalchemy import bindparam, delete, func, select, text, update

from app.infrastructure.schema import id_key, jobs
from app.modules.assets.schema import assets
from .schema import analyses, batches, citations, documents, events, knowledge_cards as cards, operations, requests


STUDY_UNAVAILABLE = "来源不可用的回顾卡"


def personal_fields(payload):
    return {k: v for k, v in payload.items()
            if k in {"user_notes", "paused", "due_date", "interval", "scope_ref"}}


def _references(document, path, ids):
    # Only a prefilter. Match kind, exact IDs and revision order on the original JSON.
    # MySQL 8.4 can lose correlated JSON_TABLE matches when EXISTS becomes a semijoin.
    source = text(":path COLUMNS (source_id LONGTEXT COLLATE utf8mb4_bin PATH '$')").bindparams(
        bindparam("path", path, unique=True)
    )
    keys = func.json_table(document, source).table_valued("source_id")
    match = select(1).select_from(keys).where(func.rtrim(keys.c.source_id).in_(ids))
    return match.limit(1).scalar_subquery().is_not(None)


def forget(tx, kind, ids):
    """Withdraw generated text but retain user notes and the original per-source revision steps."""
    order = {id: i for i, id in enumerate(ids)}

    def key(source):
        if kind == "note":
            return source.get("note_id")
        if source.get("kind") == kind:
            return source.get("id")

    c = cards.c
    field = "note_id" if kind == "note" else "id"
    targets = [id_key(id) for id in order]
    related = _references(c.sources_json, "$[*]." + field, targets) | _references(
        c.payload_json, "$.history[*].sources[*]." + field, targets
    )
    if kind == "note":
        related |= c.note_id.in_(ids)
    query = select(c.id, c.note_id, c.kind, c.sources_json, c.payload_json, c.revision)
    for card in tx.conn.execute(query.where(c.library_id == tx.lid, related)):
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
                values["title"] = STUDY_UNAVAILABLE
            payload = personal_fields(payload)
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
    c = batches.c
    keys = func.json_extract(c.items_json, "$[*].note_id", type_=c.items_json.type)
    query = select(c.id, func.json_length(c.items_json), keys).where(
        c.library_id == tx.lid, _references(c.items_json, "$[*].note_id", selected)
    )
    groups = defaultdict(list)
    for bid, size, note_ids in tx.conn.execute(query):
        # Do not shift a title to its neighbour if a historical item is missing its note_id.
        if len(note_ids) != size:
            raise KeyError("note_id")
        positions = tuple(i for i, nid in enumerate(note_ids) if id_key(nid) in selected)
        if positions:
            groups[positions].append(bid)
    for positions, batch_ids in groups.items():
        patches = [v for i in positions for v in (f"$[{i}].title", "已删除笔记")]
        for group in batched(batch_ids, 256):
            tx.conn.execute(update(batches).where(c.id.in_(group)).values(
                items_json=func.json_set(c.items_json, *patches)))
    tx.conn.execute(delete(analyses).where(analyses.c.note_id.in_(ids)))
