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
    tx.conn.execute(delete(blocks).where(blocks.c.note_id == note["id"]))


def remove(tx, ids):
    for table in (documents, blocks):
        tx.conn.execute(delete(table).where(table.c.note_id.in_(ids)))
