"""Keep the searchable document in sync with the note in the same transaction."""

import unicodedata

from sqlalchemy import bindparam, delete
from sqlalchemy.dialects.mysql import insert

from .schema import blocks, documents


def norm(s):
    return unicodedata.normalize("NFC", s).casefold()


def document(lid, note):
    return dict(note_id=note["id"], library_id=lid, title_search=norm(note["title"]),
                body_search=norm(note["markdown"]), source_revision=note["revision"],
                content_hash=note["content_hash"], parser_version="1")


_INSERT = insert(documents)
_REFRESH = _INSERT.on_duplicate_key_update(**{c.name: c for c in _INSERT.inserted if not c.primary_key})
_CLEAR_BLOCKS = delete(blocks).where(blocks.c.note_id.in_(bindparam("ids", expanding=True)))


def index(tx, note, _parsed=None):
    tx.conn.execute(_REFRESH, document(tx.lid, note))
    # Legacy backups can contain derived excerpts. Never leave stale text after an edit.
    if note["id"] not in getattr(tx, "imported_notes", ()):
        clear_blocks(tx, [note["id"]])


def clear_blocks(tx, ids):
    tx.conn.execute(_CLEAR_BLOCKS, {"ids": ids})


def remove(tx, ids):
    tx.conn.execute(delete(documents).where(documents.c.note_id.in_(ids)))
    clear_blocks(tx, ids)
