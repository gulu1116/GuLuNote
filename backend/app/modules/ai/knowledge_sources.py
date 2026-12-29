"""Source snapshots and local change detection for confirmed knowledge outputs."""

from sqlalchemy import select

from app.core.types import digest
from app.core.errors import Problem
from app.modules.notes import service as notes
from app.modules.catalog.service import path
from . import global_extras, materials, retrieval, sources, task_history
from .history import readable
from .schema import requests, citations


def snapshot(tx, evidence):
    rows = []
    for e in evidence:
        kind = e.get("source_kind", "note")
        item = {k: e[k] for k in ["note_id", "content_hash", "excerpt", "title", "source_revision"]}
        item.update(kind=kind, id=e.get("source_id") or e["note_id"], path=e["path_json"])
        if kind in global_extras.SOURCE_KINDS:
            item["metadata_json"] = e.get("metadata_json")
        if kind == "note":
            item["body_hash"] = digest(notes.get(tx.conn, tx.lid, e["note_id"])["markdown"])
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


def inspect(tx, snapshots, request_id=None):
    result = []
    tasks = project_lookup = None
    for old in snapshots:
        item = {**old, "status": "current", "current_excerpt": old.get("excerpt", "")}
        try:
            if old["kind"] == "note":
                n = notes.get(tx.conn, tx.lid, old["id"])
                names = [f["name"] for f in path(tx.conn, tx.lid, n["folder_id"])]
                item["metadata_changed"] = n["title"] != old["title"] or names != old["path"]
                item["current_title"] = n["title"]
                item["current_path"] = names
                if digest(n["markdown"]) != old["body_hash"]:
                    item["status"] = "changed"
                    item["current_excerpt"] = retrieval.excerpt(
                        n["markdown"], retrieval.terms(old["excerpt"][:300])
                    )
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
                notes.get(tx.conn, tx.lid, a["owner_note_id"])
                if a["sha256"] != old["content_hash"]:
                    item["status"] = "changed"
        except Problem:
            item.update(
                status="missing", excerpt="", current_excerpt="", title="来源当前不可用", path=[]
            )
        result.append(item)
    return result
