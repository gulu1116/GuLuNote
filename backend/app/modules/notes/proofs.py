"""Build note edit proofs from one read snapshot, including every in-scope tag link."""

from sqlalchemy import bindparam, select

from app.modules.catalog.queries import tag_links
from app.modules.catalog.schema import note_tags, tags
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


_LABELS = tag_links(
    bindparam("lid"), bindparam("ids", expanding=True), tags.c.name, note_tags.c.library_id == bindparam("lid")
)


def edit_view(tx, nid):
    """Sign this library's raw links. Display the tags that belong here, in ID order."""
    raw, ids, names = [], [], []
    for _, tid, visible, name, owned in tx.conn.execute(_LABELS, {"lid": tx.lid, "ids": [nid]}):
        if owned:
            raw.append(tid)
        if visible is not None:
            ids.append(visible)
            names.append(name)

    def describe(row, event_id=None):
        return {
            **row, **sign_note(tx.sign, row, raw), "event_id": event_id,
            "tags": names, "tag_ids": ids, "tree_revision": str(tx.head["tree_revision"]),
        }

    return describe


def note_signer(tx, ids):
    """Reuse only within the transaction while tags and authorization stay unchanged."""
    grouped = {nid: [] for nid in ids}
    for nid, tid in tx.conn.execute(
        select(note_tags.c.note_id, note_tags.c.tag_id)
        .where(note_tags.c.library_id == tx.lid, note_tags.c.note_id.in_(grouped))
        .order_by(note_tags.c.tag_id)
    ):
        grouped[nid].append(tid)
    return lambda row: sign_note(tx.sign, row, grouped[row["id"]])


def note_proofs(tx, rows):
    if not rows:
        return []
    sign = note_signer(tx, (row["id"] for row in rows))
    return [sign(row) for row in rows]


def note_proof(tx, row):
    return note_signer(tx, [row["id"]])(row)
