"""Confirmed project/study cards and source watches; no model calls in read paths."""

from datetime import timedelta
from itertools import batched
from sqlalchemy import delete, func, literal, select, update
from app.core.errors import require, Problem
from app.core.types import uid, now, iso, digest, canonical
from app.modules import features
from app.modules.notes import read as note_read, service as notes
from app.modules.notes.schema import notes as note_table
from app.modules.notes.scope import scope_query, validate_scope
from app.modules.captures.calendar import day_key
from app.modules.tasks.dates import Clock
from app.modules.tasks.schema import tasks
from . import knowledge_sources, sources
from .collections import member_ids
from .history import readable, recent_page
from .schema import knowledge_cards as cards, collections
from .withdrawal import STUDY_UNAVAILABLE, personal_fields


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
            filters = tx.conn.scalar(select(collections.c.filters_json).where(
                collections.c.id == collection, collections.c.library_id == tx.lid
            ))
            require(filters is not None, "NOT_FOUND", "原合集已删除，请重新选择范围", 404)
            ids = list(member_ids(tx.conn, tx.lid, filters, verify_members=True))
            scope = {"kind": "selected_notes", "note_ids": ids}
            validate_scope(scope)
        else:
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
    # Historical card membership includes active rows under a hidden folder.
    selection = sources.note_scope(scope)
    if selection.get("kind") == "selected_notes":
        validate_scope(selection)
        return note_read.checked_ids(tx.conn, tx.lid, selection["note_ids"],
                                     include_archived=selection.get("include_archived", True))
    query = scope_query(tx.conn, tx.lid, selection, include_blocked=True)
    return tx.conn.scalars(query.with_only_columns(note_table.c.id)).all()


def get(tx, id, *columns):
    query = select(*(columns or (cards,))).where(cards.c.id == id, readable(cards, tx.library))
    row = tx.conn.execute(query).mappings().first()
    require(row, "NOT_FOUND", "卡片不存在", 404)
    return row


def missing_title(kind, title):
    return STUDY_UNAVAILABLE if kind == "study" else title


def matches(tx, query, term, limit):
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

    # These IDs are already authorized by the search in this same read snapshot.
    proofs = select(c.id, c.request_id, c.sources_json).where(c.library_id == tx.lid)
    for group in batched(candidates, 128):
        uncertain = [id for id in group if candidates[id] is not None]
        inspected, deferred = {}, {}
        if uncertain:
            checks = []
            for id, request, evidence in tx.conn.execute(proofs.where(c.id.in_(uncertain))):
                # Checking availability alone avoids reading large bodies outside the requested page.
                if len(uncertain) > limit and all(s["kind"] == "note" for s in evidence):
                    deferred[id] = {s["id"] for s in evidence}
                else:
                    inspected[id] = evidence
                    checks.append((request, evidence))
            knowledge_sources.inspect_groups(tx, checks)
        ids = {nid for refs in deferred.values() for nid in refs}
        visible = {row.id for row in note_read.visible_rows(tx.conn, tx.lid, ids, note_table.c.id)}
        missing = {id for id, refs in deferred.items() if not refs <= visible}
        missing.update(id for id, refs in inspected.items() if unavailable(refs))
        for id in group:
            if candidates[id] is None or (id in missing) == candidates[id]:
                yield id, inspected.get(id)


def page(tx, term, offset, limit, *, kind, include_summary, note_id, request_id, due):
    term = term.strip().casefold()
    c = cards.c
    kinds = [kind] if kind else ["project", "study"]
    if not kind and include_summary:
        kinds.append("summary")
    filters = [c.kind.in_(kinds)]
    if note_id:
        filters.append(c.note_id == note_id)
    if request_id:
        filters.append(c.request_id == request_id)
    if due:
        today = Clock.read(tx.conn, tx.library).today.isoformat()
        filters.extend((
            c.kind == "study", c.payload_json["paused"].as_boolean().is_(False),
            c.payload_json["due_date"].as_string() <= today,
        ))
    checked = {}
    if term:
        ordered = select(cards).order_by(c.updated_at.desc(), c.id)
        query = ordered.where(readable(cards, tx.library), *filters)
        next_offset = None
        for index, (id, proof) in enumerate(matches(tx, query, term, limit)):
            if index < offset:
                continue
            if len(checked) == limit:
                next_offset = offset + limit
                break
            checked[id] = proof
        page_query = ordered.where(c.library_id == tx.lid, c.id.in_(checked))
        rows = tx.conn.execute(page_query).mappings() if checked else ()
    else:
        rows, next_offset = recent_page(tx.conn, tx.library, c.updated_at, offset, limit, *filters)
    return {"items": details(tx, rows, checked), "next_offset": next_offset}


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
    data = {k: row[k] for k in ["id", "kind", "title", "note_id", "request_id", "scope_json"]}
    if missing:
        payload = personal_fields(payload)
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
    request, evidence = sources.confirmed(tx, cmd.request_id, "workflow")
    require(request["workflow"] == cmd.kind, "INVALID_INPUT", "生成结果与卡片类型不符", 422)
    snapshots = knowledge_sources.snapshot(tx, evidence)
    result = request["result_json"]
    study = cmd.kind == "study"
    items = result["cards"] if study else [result]
    slots = {str(i): item for i, item in enumerate(items)}
    c = cards.c
    ids = dict(tx.conn.execute(select(c.slot, c.id).where(
        c.library_id == tx.lid, c.epoch == tx.epoch, c.request_id == request["id"], c.slot.in_(slots)
    )).all())
    # A repeated confirmation may need only the slots the user removed.
    zone = features.setting(tx.conn, tx.library, "timezone") if study and len(ids) < len(slots) else None
    pending = []
    for slot, item in slots.items():
        if slot in ids:
            continue
        old = get(tx, cmd.card_id) if cmd.card_id else None
        if old:
            require(old["kind"] == cmd.kind and old["revision"] == int(cmd.expected_revision),
                    "REVISION_CONFLICT", "卡片已变化，请重新打开")
            id = old["id"]
            data = dict(old["payload_json"])
            previous = dict(revision=str(old["revision"]), updated_at=iso(old["updated_at"]),
                            body=old["body"], sources=old["sources_json"], request_id=old["request_id"])
            data["history"] = [previous, *data.get("history", [])[:9]]
            data.pop("source_deleted", None)
        else:
            id, data = uid(), {}
        ids[slot] = id
        data["scope_ref"] = cmd.scope_ref
        if study:
            data.update(
                question=item["question"],
                answer=item["answer"],
                quote=item["quote"],
                due_date=day_key(now(), zone).isoformat(),
                interval=0,
                paused=False,
            )
        else:
            members = scope_ids(tx, request["scope_json"])
            data.update(scope_signature=digest(sorted(members)), scope_count=len(members))
        values = dict(
            epoch=tx.epoch,
            kind=cmd.kind,
            title=(data["question"] if study else cmd.title).strip() or "项目接续卡",
            body=item["answer"],
            request_id=request["id"],
            slot=slot,
            sources_json=snapshots,
            scope_json=request["scope_json"],
            payload_json=data,
            revision=old["revision"] + 1 if old else 1,
            updated_at=now(),
        )
        if old:
            tx.conn.execute(update(cards).where(c.id == id).values(**values))
        else:
            pending.append(dict(id=id, library_id=tx.lid, created_at=now(), **values))
    if pending:
        tx.conn.execute(cards.insert(), pending)
    return {"ids": [ids[slot] for slot in slots]}


def summary_body(text, references):
    return "> AI 整理内容，请结合原始资料核对。\n\n" + text + "\n\n## 原始资料\n\n" + "\n".join(references)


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


def refresh_summary(tx, id, cmd):
    c = cards.c
    row = get(tx, id, c.kind, c.note_id, c.payload_json, c.sources_json, c.revision)
    require(row["kind"] == "summary", "INVALID_INPUT", "不是已保存的资料总结", 422)
    n = note_read.get(tx.conn, tx.lid, row["note_id"])
    require(
        str(n["revision"]) == cmd.expected_revision,
        "REVISION_CONFLICT",
        "这篇总结已有编辑，请重新核对",
    )
    r, evidence = sources.confirmed(tx, cmd.request_id, "target")
    require(
        r["target"] == {"note_id": n["id"], "revision": cmd.expected_revision},
        "REVISION_CONFLICT",
        "总结在生成期间已变化，请重新核对",
    )
    allowed = {s["note_id"] for s in row["sources_json"] if s.get("note_id")}
    require(
        all(e["note_id"] in allowed for e in evidence),
        "INVALID_INPUT",
        "更新资料超出原来源，请另存新笔记",
        422,
    )
    body = summary_body(r["result_json"]["answer"], (
        f"- [来源 {i+1}](note:{e['note_id']})" for i, e in enumerate(evidence)
    ))
    _, result = notes.save(tx, n, body, save_kind="protected")
    payload = dict(row["payload_json"])
    payload.pop("source_deleted", None)
    tx.conn.execute(
        update(cards).where(c.id == id).values(
            request_id=r["id"],
            epoch=tx.epoch,
            sources_json=knowledge_sources.snapshot(tx, evidence),
            scope_json=r["scope_json"],
            payload_json=payload,
            revision=row["revision"] + 1,
            updated_at=now(),
        )
    )
    return result


def remove(tx, id, cmd):
    row = get(tx, id, cards.c.revision)
    require(row["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "卡片已变化")
    tx.conn.execute(delete(cards).where(cards.c.id == id))
    return {"deleted": True}


def update_card(tx, id, cmd):
    c = cards.c
    review = (c.sources_json, c.request_id, c.payload_json) if cmd.review else ()
    row = get(tx, id, c.kind, c.revision, *review)
    require(
        row["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "卡片已变化，请重新打开"
    )
    patch = cmd.model_dump(include={"user_notes", "paused", "question", "answer"}, exclude_none=True)
    if cmd.review:
        payload = row["payload_json"] | patch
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
        patch.update(
            interval=interval,
            due_date=(Clock.read(tx.conn, tx.library).today + timedelta(days=[1, 3, 7, 14, 30][interval])).isoformat(),
        )
    values = dict(revision=row["revision"] + 1, updated_at=now())
    if cmd.answer is not None:
        patch["manually_edited"] = True
        values["body"] = cmd.answer
    if cmd.question is not None and row["kind"] == "study":
        values["title"] = cmd.question
    if patch:
        # Only non-null scalar fields. Keep earlier revisions and sources in MySQL.
        values["payload_json"] = func.json_merge_patch(c.payload_json, literal(patch, c.payload_json.type))
    tx.conn.execute(update(cards).where(c.id == id).values(**values))
    return {"id": id, "revision": str(values["revision"])}
