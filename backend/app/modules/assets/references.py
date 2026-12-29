"""Attachment ownership and outgoing note links under the library head lock."""

from sqlalchemy import delete

from .schema import refs, links


def add_refs(tx, kind, owner, ids):
    if ids:
        tx.conn.execute(refs.insert(), [
            dict(asset_id=id, ref_kind=kind, ref_owner_id=owner) for id in ids
        ])


def clear_links(tx, ids):
    tx.conn.execute(delete(refs).where(refs.c.ref_kind == "current", refs.c.ref_owner_id.in_(ids)))
    tx.conn.execute(delete(links).where(links.c.source_id.in_(ids)))


def write_links(tx, nid, document):
    """Replace links after ownership and readiness have been checked under the head lock."""
    ns, ids = document.note_ids, document.asset_ids
    if nid not in getattr(tx, "imported_notes", ()):
        clear_links(tx, [nid])
    add_refs(tx, "current", nid, ids)
    if ids:
        tx.conn.execute(delete(refs).where(refs.c.asset_id.in_(ids), refs.c.ref_kind == "pending_insert"))
    if ns:
        tx.conn.execute(
            links.insert(), [dict(source_id=nid, target_id=id, library_id=tx.lid) for id in ns]
        )
