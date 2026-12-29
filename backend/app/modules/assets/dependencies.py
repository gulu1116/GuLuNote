"""Check live dependencies even when a derived attachment reference is missing."""

from sqlalchemy import select

from app.core.types import digest
from app.modules.notes import service as notes
from app.modules.notes.document_parser import linked_assets
from app.modules.notes.schema import versions
from .schema import refs, uploads


def protections(tx, note, ids, links=None):
    if not ids:
        return {}
    reasons = {aid: set() for aid in ids}
    if links is None:
        links = tx.conn.execute(select(refs).where(refs.c.asset_id.in_(ids)))
    for aid, kind, _ in links:
        reasons[aid].add(kind)
    current = {aid for aid in ids if "current" not in reasons[aid]}
    if current:
        for aid in current & linked_assets(note["markdown"]):
            reasons[aid].add("current")
    missing = {aid for aid in ids if "version" not in reasons[aid]}
    if missing:
        query = select(versions.c.markdown).where(versions.c.note_id == note["id"])
        with tx.conn.execute(query.execution_options(yield_per=8)) as rows:
            for body in rows.scalars():
                for aid in missing & linked_assets(body):
                    reasons[aid].add("version")
                    missing.remove(aid)
                if not missing:
                    break
    return {aid: sorted(values) for aid, values in reasons.items()}


def dependencies(tx, asset):
    aid = asset["id"]
    owner = asset["owner_note_id"]
    if asset.get("capture_id"):
        from app.modules.captures.access import readable

        if (not tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1))
                and tx.conn.scalar(select(uploads.c.id).where(
                    uploads.c.id == asset["upload_id"], uploads.c.library_id == tx.lid,
                    uploads.c.capture_id == asset["capture_id"], uploads.c.note_id.is_(None),
                    uploads.c.reserved_asset_id == aid, uploads.c.state == "cancelled",
                    uploads.c.sha256 == asset["sha256"], uploads.c.received_bytes == asset["bytes"]))):
            return [], digest(["released", aid, asset["upload_id"], asset["capture_id"], asset["sha256"]])
        reason = "capture" if readable(tx.conn, tx.lid, asset["capture_id"]) else "pending_or_trashed"
        return [reason], digest([aid, reason, asset["capture_id"]])
    note = notes.get(tx.conn, tx.lid, owner)
    reasons = protections(tx, note, {aid})[aid]
    return reasons, digest([owner, aid, asset["sha256"], note["revision"], reasons])
