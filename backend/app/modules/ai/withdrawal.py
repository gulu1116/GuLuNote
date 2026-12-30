"""Redact generated output when its original source has been deleted."""

from collections import defaultdict
from itertools import batched, chain

from sqlalchemy import bindparam, delete, func, select, text, update

from app.infrastructure.schema import id_key, jobs
from app.modules.assets.schema import assets
from .schema import analyses, batches, citations, documents, events, knowledge_cards as cards, operations, requests


STUDY_UNAVAILABLE = "来源不可用的回顾卡"
PERSONAL_FIELDS = {"user_notes", "paused", "due_date", "interval", "scope_ref"}


def personal_fields(payload):
    return {k: v for k, v in payload.items() if k in PERSONAL_FIELDS}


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
    payload = c.payload_json
    query = select(
        c.id, c.note_id, c.kind, c.sources_json, func.json_keys(payload, type_=payload.type),
        func.json_length(payload, "$.history"),
        func.json_extract(payload, "$.history[*].sources", type_=payload.type),
    ).where(c.library_id == tx.lid, related)
    groups = defaultdict(list)
    for cid, owner, card_kind, sources, fields, size, history in tx.conn.execute(query):
        hits = {i: ref for i, s in enumerate(sources) if (ref := key(s)) in order}
        steps = set(hits.values())
        if kind == "note" and owner in order:
            steps.add(owner)
        live = None
        if steps:
            live = (tuple(hits), card_kind == "study", tuple(k for k in fields if k in PERSONAL_FIELDS))
        removed = []
        if len(history or ()) != (size or 0):
            raise KeyError("sources")
        for i, group in enumerate(history or ()):
            lost = {key(s) for s in group} & order.keys()
            if lost:
                # Only the first deletion touching a shared entry used to revise the card.
                steps.add(min(lost, key=order.get))
                removed.append(i)
        if steps:
            groups[len(steps), tuple(removed), live].append(cid)

    for change, card_ids in groups.items():
        values = _card_changes(*change)
        for group in batched(card_ids, 256):
            tx.conn.execute(update(cards).where(c.id.in_(group)).values(**values))


def _card_changes(steps, removed, live):
    """Edit only the matching indexes, in reverse order so that earlier indexes stay valid."""
    c = cards.c
    values = dict(revision=c.revision + steps)
    if live is None:
        paths = [f"$.history[{i}]" for i in reversed(removed)]
        return dict(values, payload_json=func.json_remove(c.payload_json, *paths))

    hits, study, keep = live
    history = func.coalesce(c.payload_json["history"], func.json_array())
    if removed:
        history = func.json_remove(history, *(f"$[{i}]" for i in reversed(removed)))
    data = {k: c.payload_json[k] for k in keep}
    data.update(history=history, source_deleted=func.json_extract("true", "$"))
    values.update(body="", payload_json=func.json_object(*chain.from_iterable(data.items())))
    if study:
        values["title"] = STUDY_UNAVAILABLE
    if hits:
        patches = []
        for i in hits:
            patches.extend((f"$[{i}].title", "来源已删除", f"$[{i}].excerpt", "", f"$[{i}].path", func.json_array()))
        values["sources_json"] = func.json_set(c.sources_json, *patches)
    return values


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
