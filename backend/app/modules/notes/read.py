"""Note and version reads, with folder visibility evaluated at the caller's snapshot."""

from sqlalchemy import bindparam, select
from app.core.errors import Problem, require
from app.core.types import iso
from app.infrastructure.schema import id_key, tombstones
from app.modules.catalog.queries import blocked_descendants, blocked_folders, require_folder
from app.modules.catalog.schema import folders
from .schema import notes, versions


def _headers(table):
    return tuple(col for col in table.c if col.name != "markdown")


HEADER_COLUMNS = _headers(notes)


def active_in_tree(lid):
    """Predicate for a library-scoped query. Archived notes are still active."""
    return (notes.c.state == "active") & notes.c.folder_id.not_in(blocked_folders(lid))


def active_notes(lid, *columns, include_archived=False, include_blocked=False):
    state = notes.c.state == "active" if include_blocked else active_in_tree(lid)
    query = select(*(columns or (notes,))).where(notes.c.library_id == lid, state)
    return query if include_archived else query.where(notes.c.archived_at.is_(None))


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
_ARCHIVE, _ = _lookup(notes.c.id, notes.c.state, notes.c.archived_at)
_SOURCE, _ = _lookup(notes.c.id, notes.c.state, notes.c.content_hash, notes.c.archived_at)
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


def checked_source(c, lid, id):
    return _checked(c, lid, (id,), _SOURCE)[id_key(id)]._mapping


def checked_ids(c, lid, ids, *, include_archived):
    """Return distinct stored IDs, validating even archived selections in caller order."""
    if include_archived:
        return list(_checked(c, lid, ids, _STATUS))
    found = _checked(c, lid, ids, _ARCHIVE)
    return [row.id for row in found.values() if row.archived_at is None]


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


_HISTORY = select(versions).where(
    versions.c.library_id == bindparam("lid"), versions.c.note_id == bindparam("nid")
)
_VERSION = _HISTORY.where(versions.c.id == bindparam("vid"))
VERSION_ORDER = versions.c.created_at.desc(), versions.c.id.desc()
_VERSION_HEADERS = _HISTORY.with_only_columns(*_headers(versions)).order_by(*VERSION_ORDER)
MANUAL_HISTORY = _VERSION_HEADERS.with_only_columns(versions.c.id, versions.c.content_hash).where(
    versions.c.kind == "manual"
).limit(bindparam("take"))


def version_rows(c, lid, nid, vid=None):
    return c.execute(_VERSION_HEADERS if vid is None else _VERSION, {"lid": lid, "nid": nid, "vid": vid})
