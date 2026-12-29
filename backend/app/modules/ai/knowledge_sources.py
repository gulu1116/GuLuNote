"""Source snapshots and local change detection for confirmed knowledge outputs."""

from collections import defaultdict

from sqlalchemy import LargeBinary, cast, select

from app.core.types import digest
from app.core.errors import Problem
from app.modules.assets.schema import assets
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as note_table
from app.modules.catalog.service import paths_for
from . import global_extras, materials, retrieval, sources, task_history
from .history import readable
from .schema import requests, citations


def visible_bodies(tx, ids):
    """Check the folder and its ancestors with the note and release each body after hashing."""
    if not ids:
        return
    c = note_table.c
    # This utf8mb4 column can be decoded after the driver releases its packet buffer.
    query = select(c.id, c.title, cast(c.markdown, LargeBinary)).where(c.id.in_(ids), c.state == "active")
    with tx.conn.execute(notes.with_folder_status(query, tx.lid).execution_options(yield_per=1)) as rows:
        for id, title, body, folder, blocked in rows:
            if folder and not blocked:
                yield id, title, folder, body.decode("utf-8")


def snapshot(tx, evidence):
    ids = [e["note_id"] for e in evidence if e.get("source_kind", "note") == "note"]
    hashes = {nid: digest(body) for nid, _, _, body in visible_bodies(tx, ids)}
    if any(id not in hashes for id in ids):
        # Preserve the first missing, trashed or inaccessible note's exact error.
        notes.get_many(tx.conn, tx.lid, ids, check_only=True)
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


def card_tasks(tx, request_id):
    if not request_id:
        return {}
    request = tx.conn.execute(select(requests.c.kind, requests.c.state, requests.c.scope_json,
                                     requests.c.result_json).where(
        requests.c.id == request_id, readable(requests, tx.library))).mappings().first()
    if not request:
        return {}
    evidence = tx.conn.execute(select(citations).where(
        citations.c.request_id == request_id, citations.c.source_kind == "task")).mappings()
    return task_history.resolve(tx, request, evidence, card=True)


def missing(item):
    item.update(status="missing", excerpt="", current_excerpt="", title="来源当前不可用", path=[])


def inspect_notes(tx, items):
    folders = {}
    for nid, title, folder, body in visible_bodies(tx, items):
        folders[nid] = folder
        current = digest(body)
        for item in items[nid]:
            item["metadata_changed"] = title != item["title"]
            item["current_title"] = title
            if current != item["body_hash"]:
                item["status"] = "changed"
                item["current_excerpt"] = retrieval.excerpt(body, retrieval.terms(item["excerpt"][:300]))
    paths = paths_for(tx.conn, tx.lid, folders.values())
    for nid, group in items.items():
        for item in group:
            if nid not in folders:
                missing(item)
                continue
            names = [f["name"] for f in paths[folders[nid]]]
            item["metadata_changed"] |= names != item["path"]
            item["current_path"] = names


def inspect_assets(tx, items):
    if not items:
        return
    a, n = assets.c, note_table.c
    query = sources.asset_query(tx, {item["id"] for item in items}).with_only_columns(
        a.id, a.owner_note_id, a.sha256
    ).join(note_table, n.id == a.owner_note_id).where(n.state == "active")
    rows = tx.conn.execute(notes.with_folder_status(query, tx.lid))
    current = {(aid, nid): sha for aid, nid, sha, folder, blocked in rows if folder and not blocked}
    for item in items:
        key = item["id"], item["note_id"]
        if key not in current:
            missing(item)
        elif current[key] != item["content_hash"]:
            item["status"] = "changed"


def inspect(tx, snapshots, request_id=None):
    items = [dict(s) for s in snapshots]
    inspect_groups(tx, [(request_id, items)])
    return items


def inspect_groups(tx, groups):
    """Fill the display copies in one read snapshot. Task grants stay bound to their request."""
    by_note = defaultdict(list)
    attachments = []
    tasks = {}
    project_lookup = None
    for request_id, items in groups:
        for item in items:
            item.update(status="current", current_excerpt=item.get("excerpt", ""))
            try:
                if item["kind"] == "note":
                    by_note[item["id"]].append(item)
                elif item["kind"] in global_extras.SOURCE_KINDS:
                    if not global_extras.valid(tx, dict(item, source_kind=item["kind"], source_id=item["id"])):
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
                    if request_id not in tasks:
                        tasks[request_id] = card_tasks(tx, request_id)
                    t, unchanged = task_history.compare(tasks[request_id], item.get("id"), item)
                    if not unchanged:
                        item.update(
                            status="changed", current_excerpt=t["title"] + "\n" + t["description"]
                        )
                else:
                    attachments.append(item)
            except Problem:
                missing(item)
    inspect_notes(tx, by_note)
    inspect_assets(tx, attachments)
