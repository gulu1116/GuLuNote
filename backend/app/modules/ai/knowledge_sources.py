"""Source snapshots and local change detection for confirmed knowledge outputs."""

from collections import defaultdict

from sqlalchemy import LargeBinary, cast, select

from app.core.types import digest
from app.infrastructure.schema import id_key
from app.core.errors import Problem
from app.modules.assets.schema import assets
from app.modules.notes import read as notes
from app.modules.notes.schema import notes as note_table
from app.modules.catalog.queries import paths_for
from . import global_extras, materials, retrieval, sources, task_history
from .history import grouped_citations, readable_requests
from .schema import requests, citations


def visible_bodies(tx, ids):
    """Check the folder and its ancestors with the note and release each body after hashing."""
    c = note_table.c
    # Decode after the driver releases the packet for this utf8mb4 column.
    columns = c.id, c.title, c.folder_id, cast(c.markdown, LargeBinary).label("body")
    for n in notes.visible_rows(tx.conn, tx.lid, ids, *columns):
        yield n.id, n.title, n.folder_id, n.body.decode("utf-8")


def snapshot(tx, evidence):
    ids = [e["note_id"] for e in evidence if e.get("source_kind", "note") == "note"]
    hashes = {nid: digest(body) for nid, _, _, body in visible_bodies(tx, ids)}
    if any(id not in hashes for id in ids):
        # Preserve the first missing, trashed or inaccessible note's exact error.
        notes.require_notes(tx.conn, tx.lid, *ids)
    rows = []
    for e in evidence:
        kind = e.get("source_kind", "note")
        item = {k: e[k] for k in ["note_id", "content_hash", "excerpt", "title", "source_revision"]}
        item.update(kind=kind, id=e.get("source_id") or e["note_id"], path=e["path_json"])
        if kind in global_extras.SOURCE_KINDS:
            item["metadata_json"] = e.get("metadata_json")
        if kind == "note":
            item["body_hash"] = hashes[e["note_id"]]
        rows.append(item)
    return rows


def card_tasks(tx, groups):
    ids = {rid for rid, items in groups if rid and any(s["kind"] == "task" for s in items)}
    if not ids:
        return {}
    c = requests.c
    query = readable_requests(
        tx.library, c.id, c.kind, c.state, c.scope_json, c.result_json["citations"].label("cited")
    ).where(c.id.in_(ids))
    found = {r["id"]: r for r in tx.conn.execute(query).mappings()}
    e = citations.c
    evidence = grouped_citations(tx.conn, found, e.source_id, e.source_kind, e.evidence_id, e.state,
                                 e.title, e.excerpt, e.source_revision, e.content_hash, source_kind="task")
    return {(rid, source["source_id"]): (source, change) for rid, source, change
            in task_history.resolve(tx, found, evidence, card=True)}


def missing(item):
    item.update(status="missing", excerpt="", current_excerpt="", title="来源当前不可用", path=[])


def inspect_notes(tx, items):
    folders = {}
    for nid, title, folder, body in visible_bodies(tx, items):
        folders[nid] = folder
        current = digest(body)
        # Cards and earlier revisions often cite the same passage of this note.
        excerpts = {}
        for item in items[nid]:
            item["metadata_changed"] = title != item["title"]
            item["current_title"] = title
            if current != item["body_hash"]:
                item["status"] = "changed"
                prefix = item["excerpt"][:300]
                if prefix not in excerpts:
                    excerpts[prefix] = retrieval.excerpt(body, retrieval.terms(prefix))
                item["current_excerpt"] = excerpts[prefix]
    paths = paths_for(tx.conn, tx.lid, folders.values())
    for nid, group in items.items():
        if nid not in folders:
            for item in group:
                missing(item)
            continue
        names = [f["name"] for f in paths[folders[nid]]]
        for item in group:
            item["metadata_changed"] |= names != item["path"]
            item["current_path"] = names.copy()


def inspect_assets(tx, items):
    if not items:
        return
    a, n = assets.c, note_table.c
    query = select(a.id, a.owner_note_id, a.sha256).join(
        note_table, n.id == a.owner_note_id
    ).where(n.state == "active")
    visible = sources.asset_rows(tx, {item["id"] for item in items}, notes.with_folder_status(query, tx.lid))
    for item in items:
        row = visible[item["id"]]
        if not row or not row.folder or row.blocked or row.owner_note_id != item["note_id"]:
            missing(item)
        elif row.sha256 != item["content_hash"]:
            item["status"] = "changed"


def inspect(tx, snapshots, request_id=None):
    items = [dict(s) for s in snapshots]
    inspect_groups(tx, [(request_id, items)])
    return items


def inspect_groups(tx, groups):
    """Fill the display copies in one read snapshot. Task grants stay bound to their request."""
    by_note = defaultdict(list)
    attachments = []
    tasks = card_tasks(tx, groups)
    valid_extra = global_extras.validator(tx, (s for _, items in groups for s in items), card=True)
    project_lookup = None
    for request_id, items in groups:
        for item in items:
            item.update(status="current", current_excerpt=item.get("excerpt", ""))
            try:
                if item["kind"] == "note":
                    by_note[item["id"]].append(item)
                elif item["kind"] in global_extras.SOURCE_KINDS:
                    if not valid_extra(item):
                        raise Problem("NOT_FOUND", "来源已变化", 410)
                elif item["kind"] == "project":
                    if project_lookup is None:
                        ids = {s["id"] for _, items in groups for s in items if s["kind"] == "project"}
                        project_lookup = materials.project_lookup(tx, ids)
                    project = project_lookup(item["id"])
                    if project["content_hash"] != item["content_hash"]:
                        item.update(status="changed", current_title=project["title"],
                                    current_excerpt=project["excerpt"])
                elif item["kind"] == "task":
                    t = task_history.card_change(tasks, id_key(request_id), item)
                    if t is not None:
                        item.update(
                            status="changed", current_excerpt=t["title"] + "\n" + t["description"]
                        )
                else:
                    attachments.append(item)
            except Problem:
                missing(item)
    inspect_notes(tx, by_note)
    inspect_assets(tx, attachments)
