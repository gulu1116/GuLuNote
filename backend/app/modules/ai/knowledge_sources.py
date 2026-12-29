"""Source snapshots and local change detection for confirmed knowledge outputs."""

from collections import defaultdict

from sqlalchemy import LargeBinary, cast, select

from app.core.types import digest
from app.core.errors import Problem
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


def inspect(tx, snapshots, request_id=None):
    result, by_note = [], defaultdict(list)
    tasks = project_lookup = None
    for old in snapshots:
        item = {**old, "status": "current", "current_excerpt": old.get("excerpt", "")}
        result.append(item)
        try:
            if old["kind"] == "note":
                by_note[old["id"]].append(item)
            elif old["kind"] in global_extras.SOURCE_KINDS:
                if not global_extras.valid(tx, dict(old, source_kind=old["kind"], source_id=old["id"])):
                    raise Problem("NOT_FOUND", "来源已变化", 410)
            elif old["kind"] == "project":
                if project_lookup is None:
                    project_lookup = materials.project_lookup(tx, [s["id"] for s in snapshots if s["kind"] == "project"])
                project = project_lookup(old["id"])
                if project["content_hash"] != old["content_hash"]:
                    item.update(status="changed", current_title=project["title"],
                                current_excerpt=project["excerpt"])
            elif old["kind"] == "task":
                if tasks is None:
                    tasks = card_tasks(tx, request_id)
                t, unchanged = task_history.compare(tasks, old.get("id"), old)
                if not unchanged:
                    item.update(
                        status="changed", current_excerpt=t["title"] + "\n" + t["description"]
                    )
            else:
                a = sources.asset(tx, old["id"])
                if a["owner_note_id"] != old["note_id"]:
                    raise Problem("NOT_FOUND", "来源已变化", 410)
                notes.get_many(tx.conn, tx.lid, [a["owner_note_id"]], check_only=True)
                if a["sha256"] != old["content_hash"]:
                    item["status"] = "changed"
        except Problem:
            missing(item)
    inspect_notes(tx, by_note)
    return result
