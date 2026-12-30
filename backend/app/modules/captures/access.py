"""原号查询和同号重放共用当前对象的可读性检查。"""

from itertools import batched
from sqlalchemy import select
from app.core.errors import require
from app.modules import features
from app.modules.notes import service as notes
from app.modules.tasks.read import find
from .schema import capture_entries, captures, conversions


def verify(tx, cmd):
    require((cmd.library_id, cmd.library_epoch) == (tx.lid, tx.epoch),
            "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
    require(cmd.authorization_version == str(tx.head["authorization_version"]),
            "AUTHORIZATION_CHANGED", "Check permissions", 403)


def enabled(tx, *keys):
    values = features.local(tx.conn, tx.library, *(key + "_enabled" for key in keys))
    return all(values[key + "_enabled"] is True for key in keys)


def permit(tx, key):
    require(enabled(tx, key), "FEATURE_DISABLED", "Enable this feature first", 403)


def readable_ids(conn, lid, ids):
    current = select(captures.c.capture_id).where(captures.c.library_id == lid, captures.c.trashed_at.is_(None))
    return {
        cid for batch in batched(ids, 512)
        for cid in conn.scalars(current.where(captures.c.capture_id.in_(batch)))
    }


def readable(conn, lid, capture_id):
    return any(readable_ids(conn, lid, [capture_id]))


def with_entries(lid, *columns):
    c, e = captures, capture_entries
    # One optional entry per (library, capture). Timeline-only rows must survive.
    return select(*(columns or (c, e.c.note_id)), e.c.block_id).select_from(c).outerjoin(
        e, (c.c.capture_id == e.c.capture_id) & (c.c.library_id == e.c.library_id)
    ).where(c.c.library_id == lid)


def capture(tx, cid, *, trash=False, check_only=False):
    query = (select(captures.c.trashed_at).where(captures.c.library_id == tx.lid)
             if check_only else with_entries(tx.lid))
    row = tx.conn.execute(query.where(captures.c.capture_id == cid)).mappings().first()
    require(row and bool(row["trashed_at"]) == trash, "NOT_FOUND", "Capture unavailable", 404)
    return dict(row)


def target(tx, kind, tid):
    if kind == "project":
        from app.modules.projects.relations import subject
        return subject(tx, kind, tid)
    if kind == "note":
        return notes.get(tx.conn, tx.lid, tid, body=False)
    row = find(tx.conn, tx.lid, tid)
    require(not row.get("trashed_at"), "NOT_FOUND", "Task unavailable", 404)
    return row


def conversion(tx, conversion_id):
    row = tx.conn.execute(select(conversions).where(
        conversions.c.library_id == tx.lid, conversions.c.id == conversion_id,
    )).mappings().first()
    require(row, "NOT_FOUND", "Conversion unavailable", 404)
    return row


def check_receipt(tx, parts, data):
    kind = parts[0]
    if kind == "captures":
        capture(tx, data["id"], trash=parts[-1] == "trash", check_only=True)
        if data.get("note_id"):
            notes.require_notes(tx.conn, tx.lid, data["note_id"])
    if kind == "day-records":
        notes.require_notes(tx.conn, tx.lid, data["note_id"])
    if kind == "conversions":
        row = conversion(tx, data["conversion_id"])
        if row["source_type"] == "capture":
            capture(tx, row["source_id"], check_only=True)
        else:
            notes.require_notes(tx.conn, tx.lid, row["source_id"])
        if not (parts[-1] == "undo" and data.get("recycled")):
            target(tx, row["target_type"], row["target_id"])
