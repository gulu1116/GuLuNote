"""Read and sign capture state from one snapshot, in source order."""

from collections import defaultdict
from datetime import timedelta
from itertools import batched

from sqlalchemy import select

from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.uow import SignedSnapshot
from app.modules.assets.schema import assets, refs
from app.modules.notes import service as notes
from app.modules.notes.document_parser import checkboxes
from app.modules.notes.proofs import note_proofs
from . import access, diary
from .calendar import day_key
from .schema import captures as c, conversions as v, inline_todos as t


def attachments(conn, lid, ids):
    grouped = defaultdict(list)
    query = select(assets.c.capture_id, assets.c.id, assets.c.original_name, assets.c.mime,
                   assets.c.sha256, assets.c.bytes).join(refs, refs.c.asset_id == assets.c.id).where(
        assets.c.library_id == lid, assets.c.capture_id.in_(ids), assets.c.state == "ready",
        refs.c.ref_kind == "capture", refs.c.ref_owner_id == assets.c.capture_id,
    ).order_by(assets.c.id)
    for a in conn.execute(query):
        grouped[a.capture_id].append(dict(id=a.id, name=a.original_name, mime=a.mime,
                                          sha256=a.sha256, size=a.bytes))
    return grouped


def targets(conn, lid, kind, ids):
    grouped = defaultdict(list)
    query = select(v.c.id, v.c.source_id, v.c.target_id, v.c.target_type, v.c.line_id, v.c.created_at).where(
        v.c.library_id == lid, v.c.source_type == kind, v.c.source_id.in_(ids),
        v.c.undone_at.is_(None)).order_by(v.c.created_at.desc())
    for r in conn.execute(query):
        grouped[r.source_id].append(dict(conversion_id=r.id, target_id=r.target_id,
            target_type=r.target_type, line_id=r.line_id, created_at=iso(r.created_at)))
    return grouped


def lines(conn, lid, kind, ids):
    grouped = defaultdict(list)
    query = select(t).where(t.c.library_id == lid, t.c.source_type == kind,
                            t.c.source_id.in_(ids)).order_by(t.c.position)
    for line in conn.execute(query).mappings():
        grouped[line["source_id"]].append(line)
    return grouped


def note_origins(tx, rows, links):
    origins = note_proofs(tx, [notes.public(row) for row in rows])
    for origin, row in zip(origins, rows, strict=True):
        origin.update(markdown=row["markdown"], targets=links[row["id"]], assets=[])
    return origins


def read_details(db, conn, lib, query, workflows):
    # Only the last day can continue in the next batch of this read snapshot.
    boundary = {}
    snapshot = None
    result = []
    for batch in batched(conn.execute(query).mappings(), 512):
        if snapshot is None:
            snapshot = SignedSnapshot(db, conn, lib)
        result.extend(details(snapshot, batch, workflows, boundary=boundary))
    return result


def details(tx, batch, workflows=None, *, relationships=None, boundary=None):
    if not batch:
        return []
    conn, lid = tx.conn, tx.lid
    scan = workflows and workflows["inline_todos_enabled"] and workflows["capture_enabled"]
    result = []
    ids = [r["capture_id"] for r in batch]
    files = attachments(conn, lid, ids)
    links = targets(conn, lid, "capture", ids) if relationships is None else relationships
    projections = diary.projections(conn, lid, batch, boundary)
    selected = {r["capture_id"] for r in batch if scan and not r["trashed_at"] and "[" in r["body"]}
    indexed = lines(conn, lid, "capture", selected) if selected else {}
    for row in batch:
        cid = row["capture_id"]
        state = signed(tx, row, files[cid], links[cid], projections[cid])
        if cid in selected:
            items = indexed[cid]
            # A capture written with scanning disabled has no trusted line IDs.
            if not items or items[0]["source_revision"] != row["revision"]:
                items = checkboxes(row["body"])
            state["checkboxes"] = [
                dict(position=i["position"], checked=i["checked"], excerpt=i["excerpt"],
                     line_id=i.get("line_id")) for i in items
            ]
        result.append(state)
    return result


def signed(tx, row, files, links, projection):
    cid = row["capture_id"]
    state = dict(
        capture_id=cid, markdown=row["body"], day_key=str(row["day_key"]),
        captured_at=iso(row["captured_at"]), synced_at=iso(row["synced_at"]),
        timezone=row["timezone"], trashed_at=iso(row["trashed_at"]),
        source=row["source_id"], processed=row["processed"],
        assets=files, targets=links, **projection,
    )
    state.update(tx.sign("capture", {"id": cid, "revision": row["revision"]}, state))
    return state


def source(tx, cid, *, trash=False):
    row = access.capture(tx, cid, trash=trash)
    return row, detail(tx, row)


def detail(tx, row, *, previous=None, refresh_diary=False):
    if previous is None:
        return details(tx, [row])[0]
    # Capture edits and diary writes never change the capture's assets or conversions.
    projection = (diary.projections(tx.conn, tx.lid, [row])[row["capture_id"]] if refresh_diary
                  else {k: previous[k] for k in diary.PENDING})
    return signed(tx, row, previous["assets"], previous["targets"], projection)


def timeline(db, conn, lib, workflows, before, days, limit, q, unprocessed, manage, trash):
    today = day_key(now(), lib["timezone"])
    query = access.with_entries(lib["id"]).where(
        c.c.trashed_at.is_not(None) if trash else c.c.trashed_at.is_(None)
    )
    if q:
        query = query.where(c.c.body.contains(q, autoescape=True))
    if unprocessed:
        query = query.where(c.c.processed.is_(False))
    start = None
    if not manage and not trash:
        require(limit in (30, 60, 90, 120, 180, 365), "INVALID_INPUT", "Invalid day limit", 422)
        end = min(before, today + timedelta(days=1)) if before else today + timedelta(days=1)
        floor = today - timedelta(days=limit - 1)
        start = max(floor, end - timedelta(days=days)) if end > floor else floor
        query = query.where(c.c.day_key >= start, c.c.day_key < end)
        if start == floor:
            start = None
    query = query.order_by(c.c.day_key.desc(), c.c.captured_at.desc(), c.c.capture_id.desc())
    return dict(today=str(today), timezone=lib["timezone"], next_before=str(start) if start else None,
                items=read_details(db, conn, lib, query, workflows))
