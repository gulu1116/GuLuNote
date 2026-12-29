"""Build note edit proofs from one read snapshot, including every in-scope tag link."""

from collections import defaultdict

from sqlalchemy import select

from app.infrastructure.edit import proof_factory
from app.modules.catalog.schema import note_tags
from app.modules.properties import NOTE_FIELDS


def sign_note(sign, row, tags):
    state = {
        k: row[k]
        for k in (
            *NOTE_FIELDS,
            "content_hash",
            "folder_id",
            "state",
            "is_favorite",
            "is_pinned",
            "archived_at",
            "manual_folder",
            "trash_group_id",
            "trashed_at",
        )
    }
    return {
        **sign("note", row, {**state, "tag_ids": tags}),
        "property_fields": NOTE_FIELDS,
        "content_hash": row["content_hash"],
    }


def note_proofs(db, conn, library, rows):
    if not rows:
        return []
    grouped = defaultdict(list)
    for nid, tid in conn.execute(
        select(note_tags.c.note_id, note_tags.c.tag_id)
        .where(note_tags.c.library_id == library["id"], note_tags.c.note_id.in_([r["id"] for r in rows]))
        .order_by(note_tags.c.tag_id)
    ):
        grouped[nid].append(tid)
    sign = proof_factory(db, conn, library)
    return [sign_note(sign, row, grouped[row["id"]]) for row in rows]


def note_proof(db, conn, library, row):
    return note_proofs(db, conn, library, [row])[0]
