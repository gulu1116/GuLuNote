from contextlib import contextmanager

from sqlalchemy import bindparam, delete, func, select, update
from app.core.errors import require
from app.core.types import uid, now, iso, content_hash
from app.infrastructure.schema import cursors, tombstones
from app.modules import features
from app.modules.catalog.schema import note_tags
from app.modules.catalog.service import NoteDestinations, delete_folders
from app.modules.assets.references import clear_links
from app.modules.search.indexing import clear_blocks, index
from app.worker.jobs import publish
from app.modules.writing.progress import record
from .commands import NoteDraft
from .history_limit import rotate
from .document_parser import Markdown, linked_assets
from .read import MANUAL_HISTORY
from .schema import notes, versions


save_hooks = []
version_hooks = []
delete_hooks = []

_WRITER = dict(library_id=bindparam("lid"), epoch=bindparam("generation"),
               writer_id=bindparam("writer"), note_id=bindparam("nid"))
_LAST = select(cursors.c.last_seq).filter_by(**_WRITER)
_START = cursors.insert().values(**_WRITER, last_seq=bindparam("seq"))
_ADVANCE = cursors.update().filter_by(**_WRITER).values(last_seq=bindparam("seq"))


def _document(tx, nid, text, flags=None):
    inline = getattr(tx, "imported_notes", {}).get(nid)
    if inline is None:
        inline = (flags or features.local(tx.conn, tx.library, "inline_todos_enabled"))["inline_todos_enabled"]
    return text.document(with_todos=inline is True)


def run_save_hooks(tx, n, document):
    for hook in save_hooks:
        hook(tx, n, document)
    return document.asset_ids


def create(tx, cmd: NoteDraft, id=None, *, destinations=None):
    targets = destinations or NoteDestinations(tx)
    fid = targets.resolve(cmd.folder_id)
    id = id or uid()
    title = cmd.title.strip() or "未命名笔记"
    n = dict(
        id=id,
        library_id=tx.lid,
        folder_id=fid,
        title=title,
        markdown=cmd.markdown,
        content_hash=content_hash(title, cmd.markdown),
        revision=1,
        is_favorite=False,
        is_pinned=False,
        manual_folder=fid != targets.inbox,
        state="active",
        created_at=now(),
        updated_at=now(),
    )
    n["content_updated_at"] = n["updated_at"]
    tx.conn.execute(notes.insert().values(**n))
    run_save_hooks(tx, n, _document(tx, id, Markdown(n["markdown"])))
    tx.head["search_revision"] += 1
    tx.event("note", id, "create", None, 1)
    tx.change("note", id, 1)
    return {"id": id, "revision": "1"}


def save(tx, original, markdown, *, title=None, writer_id=None, client_seq="1",
         save_kind="auto", edited_at=None, user_edit=False, keep_assets=False):
    """Save against the row verified by the caller under this library head lock."""
    previous, text = original["markdown"], Markdown(markdown)
    changed = previous != markdown
    before_parts = None
    if keep_assets and changed:
        # Retain only visible text for optional word history, not both syntax trees.
        old = Markdown(previous)
        ids = old.assets
        if ids:
            before_parts = tuple(old.word_parts())
        del old
        require(ids == text.assets, "INVALID_INPUT", "Keep attachment references intact", 422)
    if save_kind == "protected":
        snapshot_version(tx, original, tx.operation_id, "protected")
    if writer_id is None:
        writer_id = tx.operation_id
    id, revision = original["id"], int(original["revision"])
    cursor = dict(lid=tx.lid, generation=tx.epoch, writer=writer_id, nid=id)
    last = tx.conn.scalar(_LAST, cursor)
    seq = int(client_seq)
    require(
        last is None or seq > last,
        "STALE_CLIENT_OPERATION",
        "旧保存序号已停止，草稿仍可取出",
    )
    title = (original["title"] if title is None else title).strip() or "未命名笔记"
    title_changed = original["title"] != title
    values = dict(title=title, revision=revision + 1, content_hash=content_hash(title, markdown))
    if changed:
        stamp = now()
        values.update(markdown=markdown, updated_at=stamp, content_updated_at=stamp, content_inferred=False)
    n = {**original, **values}
    flags = None
    if changed:
        if user_edit:
            extra = ("version_limit",) if save_kind == "manual" else ()
            flags = features.local(tx.conn, tx.library, "inline_todos_enabled", "writing_enabled",
                                   *features.RECORDING, *extra)
            record(tx, id, previous, text, edited_at=edited_at, before_parts=before_parts, flags=flags)
        document = _document(tx, id, text, flags)
        del text, before_parts
        asset_ids = run_save_hooks(tx, n, document)
    else:
        index(tx, n)
        asset_ids = None
    tx.conn.execute(update(notes).where(notes.c.id == id).values(**values))
    snapshot = _manual(tx, n, flags, asset_ids) if save_kind == "manual" else None
    tx.conn.execute(_START if last is None else _ADVANCE, {**cursor, "seq": seq})
    tx.head["search_revision"] += 1
    tx.change("note", id, n["revision"])
    stamp = now()
    tx.event("note", id, "save", n["revision"] - 1, n["revision"],
             delta={"content_hash": n["content_hash"] , "body_changed": changed, "title_changed": title_changed}, at=stamp)
    return n, dict(
        note_id=id,
        revision=str(n["revision"]),
        accepted_client_seq=client_seq,
        saved_at=iso(stamp),
        writer_id=writer_id, operation_id=tx.operation_id,
        snapshot_created=bool(snapshot),
        snapshot_id=snapshot,
        overwrote_newer_revision=False,
    )


def _manual(tx, n, flags, asset_ids):
    nid = n["id"]
    limit = flags["version_limit"] if flags else None
    # One extra row distinguishes an exactly full history from an existing backlog.
    bounded = type(limit) is int and 0 < limit <= 200
    rows = tx.conn.execute(MANUAL_HISTORY, {"lid": tx.lid, "nid": nid, "take": limit + 1 if bounded else 1}).all()
    if rows and rows[0].content_hash == n["content_hash"]:
        return None
    vid = snapshot_version(tx, n, tx.operation_id, "manual", asset_ids)
    if not bounded:
        rotate(tx, nid, limit if flags else features.setting(tx.conn, tx.library, "version_limit"))
    elif len(rows) == limit:
        # Both timestamps and the ID tie-breaker matter, especially with imported history.
        rotate(tx, nid, 1, candidates=(rows[-1].id, vid))
    return vid


def snapshot_version(tx, n, op, kind, asset_ids=None):
    vid = uid()
    tx.conn.execute(versions.insert().values(
        id=vid, note_id=n["id"], library_id=tx.lid, title=n["title"], markdown=n["markdown"],
        content_hash=n["content_hash"], operation_id=op, created_at=now(), kind=kind,
    ))
    if asset_ids is None:
        asset_ids = linked_assets(n["markdown"])
    for hook in version_hooks:
        hook(tx, asset_ids, vid)
    return vid


def _clear_todos(tx, ids):
    from app.modules.captures.schema import inline_todos

    tx.conn.execute(delete(inline_todos).where(
        inline_todos.c.library_id == tx.lid, inline_todos.c.source_type == "note",
        inline_todos.c.source_id.in_(ids)))


@contextmanager
def import_group(tx, ids):
    """New IDs only. The old empty-note pass cleared all derived links before the final save."""
    clear_blocks(tx, ids)
    clear_links(tx, ids)
    enabled = features.setting(tx.conn, tx.library, "inline_todos_enabled") is True
    if enabled:
        _clear_todos(tx, ids)
    # No hook in this import reads the event or change log. Preserve the per-note calls and order.
    with tx.batch_log():
        tx.imported_notes = dict.fromkeys(ids, enabled)
        try:
            yield
        finally:
            del tx.imported_notes


def cleanup(db, job):
    from app.modules.captures.schema import capture_entries, period_bindings

    def action(tx, _permissions):
        ids = job["payload_json"]["notes"]
        if ids:
            # Recheck the entire job, including missing or duplicate members, before cleanup.
            count = tx.conn.scalar(select(func.count()).select_from(notes).where(
                notes.c.library_id == tx.lid, notes.c.id.in_(ids), notes.c.state == "deleting"))
            require(count == len(ids), "NOTE_CHANGED", "Recheck the deletion job")
            # Only remove diary projections. Captures and their original files remain independent.
            for table in (capture_entries, period_bindings):
                tx.conn.execute(delete(table).where(table.c.library_id == tx.lid, table.c.note_id.in_(ids)))
            _clear_todos(tx, ids)
            for table in (versions, note_tags):
                tx.conn.execute(delete(table).where(table.c.library_id == tx.lid, table.c.note_id.in_(ids)))
            tx.conn.execute(delete(notes).where(notes.c.id.in_(ids)))
            tx.conn.execute(tombstones.insert(), [
                dict(library_id=tx.lid, epoch=tx.epoch, entity_type="note", entity_id=nid,
                     delete_seq=tx.head["last_change_seq"], deleted_at=now()) for nid in ids
            ])
        delete_folders(tx, job["payload_json"]["folders"])
        return {"content_deleted": True}

    publish(db, job, action)
