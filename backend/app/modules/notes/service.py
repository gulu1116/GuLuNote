from contextlib import contextmanager

from sqlalchemy import bindparam, delete, func, select, update
from app.core.errors import require, Problem
from app.core.types import uid, now, iso, content_hash
from app.infrastructure.schema import cursors, id_key, tombstones
from app.modules import features
from app.modules.catalog.schema import folders, note_tags
from app.modules.catalog.queries import blocked_descendants
from app.modules.catalog.service import NoteDestinations, delete_folders, require_folder
from app.modules.assets.references import clear_links
from app.modules.search.indexing import clear_blocks, index
from app.worker.jobs import publish
from app.modules.writing.progress import achieve, record
from .commands import NoteDraft
from .history_limit import rotate
from .document_parser import Markdown, linked_assets
from .schema import notes, versions


def _headers(table):
    return tuple(col for col in table.c if col.name != "markdown")


HEADER_COLUMNS = _headers(notes)

save_hooks = []
version_hooks = []
delete_hooks = []


def active_headers(lid):
    """Collection previews and resource lists include archives, but omit hidden subtrees."""
    blocked = blocked_descendants().where(folders.c.library_id == lid)
    return select(notes.c.id, notes.c.title, notes.c.folder_id, notes.c.updated_at).where(
        notes.c.library_id == lid, notes.c.state == "active", notes.c.folder_id.not_in(blocked)
    ).order_by(notes.c.updated_at.desc(), notes.c.id)


def with_folder_status(query, lid, *, active_for=None):
    """Keep unavailable rows so callers can report the first error or a broken binding."""
    owned = notes.c.library_id == lid
    if active_for is None:
        query = query.where(owned)
    else:
        query = query.outerjoin(notes, (notes.c.id == active_for) & owned & (notes.c.state == "active"))
    return query.add_columns(
        folders.c.id.label("folder"),
        notes.c.folder_id.in_(blocked_descendants()).label("blocked"),
    ).outerjoin(
        folders, (folders.c.id == notes.c.folder_id) & (folders.c.library_id == lid)
    )


def visible_rows(c, lid, ids, *columns):
    """Stream available notes for readers that omit inaccessible sources without error."""
    if not ids:
        return
    query = select(*columns).join(folders, folders.c.id == notes.c.folder_id).where(
        notes.c.library_id == lid, notes.c.id.in_(ids), notes.c.state == "active",
        folders.c.library_id == lid, folders.c.id != "", notes.c.folder_id.not_in(blocked_descendants()),
    )
    with c.execute(query.execution_options(yield_per=1)) as rows:
        yield from rows.mappings()


def require_available(n):
    """Validate a with_folder_status row at the caller's original check point."""
    require(n["state"] == "active", "NOTE_DELETED", "笔记已删除或正在删除", 410)
    require_folder(n["folder"], n["blocked"])


def _lookup(*columns):
    data = select(*columns)
    query = with_folder_status(data, bindparam("lid")).where(
        notes.c.id.in_(bindparam("ids", expanding=True))
    )
    return query, tuple(data.selected_columns.keys())


_STATUS, _ = _lookup(notes.c.id, notes.c.state)
_REVISIONS, _ = _lookup(notes.c.id, notes.c.state, notes.c.revision)
_HEADER = _lookup(*HEADER_COLUMNS)
_FULL = _lookup(notes)


def _checked(c, lid, ids, query):
    """One snapshot, with the same first error as reading notes in caller order."""
    if not ids:
        return {}
    rows = c.execute(query, {"lid": lid, "ids": ids})
    found = {n.id: n for n in rows}
    for id in ids:
        n = found.get(id_key(id))
        if not n:
            deleted = c.scalar(select(tombstones.c.entity_id).where(
                tombstones.c.library_id == lid, tombstones.c.entity_id == id
            ))
            raise Problem(
                "NOTE_DELETED" if deleted else "NOT_FOUND",
                "笔记已删除" if deleted else "笔记不存在",
                410 if deleted else 404,
            )
        require_available(n._mapping)
    return found


def require_notes(c, lid, *ids):
    _checked(c, lid, ids, _STATUS)


def checked_revisions(c, lid, ids):
    found = _checked(c, lid, ids, _REVISIONS)
    return [found[id_key(nid)].revision for nid in ids]


def visible_revisions(c, lid, ids):
    return {r.id: r.revision for r in visible_rows(c, lid, ids, notes.c.id, notes.c.revision)}


def get_many(c, lid, ids, *, body=True):
    ids = list(ids)
    query, keys = _FULL if body else _HEADER
    found = _checked(c, lid, ids, query)
    # Only the selected note columns belong in the result, never the appended folder status.
    return [dict(zip(keys, found[id_key(nid)], strict=False)) for nid in ids]


def get(c, lid, id, *, body=True):
    return get_many(c, lid, [id], body=body)[0]


def public(n, body=True):
    d = dict(n)
    d["revision"] = str(d["revision"])
    for k in ["created_at", "updated_at", "archived_at", "trashed_at"]:
        d[k] = iso(d[k])
    d["content_updated_at"] = iso(d.get("content_updated_at"))
    if not body:
        d.pop("markdown", None)
    return d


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
    run_save_hooks(tx, n, Markdown(n["markdown"]).document(with_todos=True))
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
    key = (
        (cursors.c.library_id == tx.lid)
        & (cursors.c.epoch == tx.epoch)
        & (cursors.c.writer_id == writer_id)
        & (cursors.c.note_id == id)
    )
    last = tx.conn.scalar(select(cursors.c.last_seq).where(key))
    require(
        last is None or int(client_seq) > last,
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
    if changed:
        if user_edit:
            record(tx, id, previous, text, edited_at=edited_at, before_parts=before_parts)
            achieve(tx, id, text)
        document = text.document(with_todos=True)
        del text, before_parts
        asset_ids = run_save_hooks(tx, n, document)
    else:
        index(tx, n)
        asset_ids = None
    tx.conn.execute(update(notes).where(notes.c.id == id).values(**values))
    snapshot = None
    if save_kind == "manual":
        latest = tx.conn.scalar(
            select(versions.c.content_hash)
            .where(versions.c.note_id == id, versions.c.kind == "manual")
            .order_by(versions.c.created_at.desc(), versions.c.id.desc())
            .limit(1)
        )
        if latest != n["content_hash"]:
            snapshot = snapshot_version(tx, n, tx.operation_id, "manual", asset_ids)
            rotate(tx, id, features.setting(tx.conn, tx.library, "version_limit"))
    if last is None:
        tx.conn.execute(
            cursors.insert().values(
                library_id=tx.lid,
                epoch=tx.epoch,
                writer_id=writer_id,
                note_id=id,
                last_seq=int(client_seq),
            )
        )
    else:
        tx.conn.execute(update(cursors).where(key).values(last_seq=int(client_seq)))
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


_HISTORY = select(versions).where(
    versions.c.library_id == bindparam("lid"), versions.c.note_id == bindparam("nid")
)
_VERSION = _HISTORY.where(versions.c.id == bindparam("vid"))
_VERSION_HEADERS = _HISTORY.with_only_columns(*_headers(versions)).order_by(
    versions.c.created_at.desc(), versions.c.id.desc()
)


def version_rows(c, lid, nid, vid=None):
    return c.execute(_VERSION_HEADERS if vid is None else _VERSION, {"lid": lid, "nid": nid, "vid": vid})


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
                tx.conn.execute(delete(table).where(table.c.note_id.in_(ids)))
            tx.conn.execute(delete(notes).where(notes.c.id.in_(ids)))
            tx.conn.execute(tombstones.insert(), [
                dict(library_id=tx.lid, epoch=tx.epoch, entity_type="note", entity_id=nid,
                     delete_seq=tx.head["last_change_seq"], deleted_at=now()) for nid in ids
            ])
        delete_folders(tx, job["payload_json"]["folders"])
        return {"content_deleted": True}

    publish(db, job, action)
