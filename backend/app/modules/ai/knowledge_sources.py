"""Source snapshots and local change detection for confirmed knowledge outputs."""

from app.core.types import digest
from app.core.errors import Problem
from app.modules.notes import service as notes
from app.modules.catalog.service import path
from . import task_history
from . import global_extras, retrieval, sources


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


def inspect(tx, snapshots, request_id=None):
    result = []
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
                from .materials import project_evidence
                project = project_evidence(tx, [old["id"]])[0]
                if project["content_hash"] != old["content_hash"]:
                    item.update(status="changed", current_title=project["title"],
                                current_excerpt=project["excerpt"])
            elif old["kind"] == "task":
                t, unchanged = task_history.compare(tx, request_id, old, card=True)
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
