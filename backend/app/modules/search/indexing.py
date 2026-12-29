"""Keep the searchable document in sync with the note in the same transaction."""

import unicodedata

from sqlalchemy import delete
from sqlalchemy.dialects.mysql import insert

from .schema import blocks, documents


def norm(s):
    return unicodedata.normalize("NFC", s).casefold()


def document(lid, note):
    return dict(note_id=note["id"], library_id=lid, title_search=norm(note["title"]),
                body_search=norm(note["markdown"]), source_revision=note["revision"],
                content_hash=note["content_hash"], parser_version="1")


def index(tx, note, _parsed=None):
    values = document(tx.lid, note)
    statement = insert(documents).values(**values)
    fields = {k: statement.inserted[k] for k in values if k != "note_id"}
    tx.conn.execute(statement.on_duplicate_key_update(**fields))
    # Legacy backups can contain derived excerpts. Never leave stale text after an edit.
    if note["id"] not in getattr(tx, "imported_notes", ()):
        clear_blocks(tx, [note["id"]])


def clear_blocks(tx, ids):
    tx.conn.execute(delete(blocks).where(blocks.c.note_id.in_(ids)))


def remove(tx, ids):
    tx.conn.execute(delete(documents).where(documents.c.note_id.in_(ids)))
    clear_blocks(tx, ids)
