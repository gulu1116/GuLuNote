"""Source snapshots and local change detection for confirmed knowledge outputs."""

from sqlalchemy import select, update
from app.core.types import digest
from app.core.errors import Problem
from app.modules.notes import service as notes
from app.modules.catalog.service import path
from . import task_history
from . import global_extras, retrieval, sources
from .schema import knowledge_cards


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


def forget(tx, kind, ids):
    """Withdraw generated text but retain user notes and the original per-source revision steps."""
    order = {id: i for i, id in enumerate(ids)}

    def key(source):
        if kind == "note":
            return source.get("note_id")
        if source.get("kind") == kind:
            return source.get("id")

    table = knowledge_cards
    for card in tx.conn.execute(select(
        table.c.id, table.c.note_id, table.c.kind, table.c.sources_json, table.c.payload_json, table.c.revision
    ).where(table.c.library_id == tx.lid)):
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
        tx.conn.execute(update(table).where(table.c.id == card.id).values(
            **values, revision=card.revision + len(changed), payload_json={**payload, "history": history}))
