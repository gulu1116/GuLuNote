from collections import defaultdict
from functools import cache
from typing import Literal

from sqlalchemy import bindparam, func, select
from app.core.errors import require
from app.infrastructure.schema import heads, id_key
from .schema import closure, folders, note_tags, sections, tags


def list_sections(conn, lid):
    query = select(sections).where(sections.c.library_id == lid)
    return [dict(row) for row in conn.execute(query).mappings()]


def descendants(lid, folder_id):
    """Subtree IDs, including the root at depth zero."""
    return select(closure.c.descendant_id).where(
        closure.c.library_id == lid, closure.c.ancestor_id == folder_id
    )


def blocked_descendants():
    """Include the inactive folder itself through its depth-zero closure row."""
    return select(closure.c.descendant_id).join(
        folders, folders.c.id == closure.c.ancestor_id
    ).where(folders.c.state != "active")


def blocked_folders(lid):
    return blocked_descendants().where(closure.c.library_id == lid)


def require_folder(found, blocked):
    require(found, "NOT_FOUND", "目录不存在", 404)
    require(not blocked, "NOTE_DELETED", "目录在回收站或正在删除，请先恢复目录", 410)


def _folder_query(lid, *columns):
    return select(*columns, folders.c.id.in_(blocked_descendants()).label("blocked")).where(
        folders.c.library_id == lid
    )


def _visible(row):
    require_folder(row, row and row.blocked)
    return row


def folder(c, lid, id, *columns):
    """With no requested fields, only check visibility."""
    query = _folder_query(lid, *columns).where(folders.c.id == id)
    return _visible(c.execute(query).first())._mapping


@cache
def _tree_query(impact: bool):
    lid, fid = bindparam("lid"), bindparam("fid")
    query = _folder_query(lid, heads.c.tree_revision).outerjoin(
        heads, heads.c.library_id == folders.c.library_id
    ).where(folders.c.id == fid)
    if not impact:
        return query
    from app.modules.notes.schema import notes

    ids = descendants(lid, fid)
    return query.add_columns(
        ids.with_only_columns(func.count()).label("folders"),
        select(func.count()).where(notes.c.folder_id.in_(ids)).label("notes"),
    )


def tree_status(c, lid, id, *, impact=False):
    return _visible(c.execute(_tree_query(impact), {"lid": lid, "fid": id}).first())


def _locations(lid, *fields):
    return _folder_query(lid, folders.c.id, folders.c.section_id, sections.c.code, *fields).outerjoin(
        sections, sections.c.id == folders.c.section_id
    )


def location(tx, id, *fields):
    """Return a verified folder and its section in the same read."""
    query = _locations(tx.lid, *fields).where(folders.c.id == id)
    return _visible(tx.conn.execute(query).first())


def location_lookup(tx, ids):
    """Read existing targets once, checking visibility in caller order."""
    query = _locations(tx.lid).where(folders.c.id.in_(ids))
    rows = {row.id: row for row in tx.conn.execute(query)} if ids else {}

    return lambda fid: _visible(rows.get(id_key(fid)))


_PATH_STATUS = _folder_query(bindparam("lid"), folders.c.id).where(
    folders.c.id.in_(bindparam("ids", expanding=True))
)
_PATH_PARTS = (
    select(closure.c.descendant_id, folders.c.id, folders.c.name)
    .join(closure, closure.c.ancestor_id == folders.c.id)
    .where(closure.c.library_id == bindparam("lid"), closure.c.descendant_id.in_(bindparam("ids", expanding=True)))
    .order_by(closure.c.depth.desc())
)


def visible_folders(c, lid, ids, *, skip=False):
    """Check the caller's ordered keys against one snapshot, including hidden ancestors."""
    ids = dict.fromkeys(ids)
    if not ids:
        return ids
    blocked = dict(c.execute(_PATH_STATUS, {"lid": lid, "ids": list(ids)}).all())
    if skip:
        return {fid: None for fid in ids if not blocked.get(id_key(fid), True)}
    for fid in ids:
        key = id_key(fid)
        require_folder(key in blocked, blocked.get(key))
    return ids


def paths_for(c, lid, ids, *, unavailable: Literal["keep", "skip", "raise"] = "keep"):
    """Default to the caller's snapshot. Otherwise omit hidden folders or fail in caller order."""
    requested = (dict.fromkeys(ids) if unavailable == "keep"
                 else visible_folders(c, lid, ids, skip=unavailable == "skip"))
    if requested:
        paths = defaultdict(list)
        for fid, id, name in c.execute(_PATH_PARTS, {"lid": lid, "ids": list(requested)}):
            paths[fid].append(dict(id=id, name=name))
        for fid in requested:
            requested[fid] = paths[id_key(fid)]
    return requested


def path(c, lid, id):
    return paths_for(c, lid, [id], unavailable="raise")[id]


def tag_links(lid, ids, *columns):
    """Include every link, even when its tag cannot be displayed in this library."""
    return select(note_tags.c.note_id, note_tags.c.tag_id, tags.c.id, *columns).outerjoin(
        tags, (tags.c.id == note_tags.c.tag_id) & (tags.c.library_id == lid)
    ).where(note_tags.c.note_id.in_(ids)).order_by(note_tags.c.tag_id)


def _note_tags(ids, *columns):
    return select(note_tags.c.note_id, *columns).join(
        tags, tags.c.id == note_tags.c.tag_id
    ).where(note_tags.c.note_id.in_(ids))


def tag_names(conn, ids, *, link_library, by_name=True):
    names = {nid: [] for nid in ids}
    if names:
        query = _note_tags(names, tags.c.name)
        if link_library is not None:
            query = query.where(note_tags.c.library_id == link_library)
        if by_name:
            query = query.order_by(tags.c.name)
        for nid, name in conn.execute(query):
            names[nid].append(name)
    return names


def tag_details(conn, ids, *, tag_library):
    """Edit views order library tags by ID. Sync keeps the original join order.
    Both omit dangling links from display. Proofs still cover the raw links.
    """
    labels = {nid: {"tags": [], "tag_ids": []} for nid in ids}
    if labels:
        query = _note_tags(labels, tags.c.id, tags.c.name)
        if tag_library is not None:
            query = query.where(tags.c.library_id == tag_library).order_by(tags.c.id)
        for nid, tid, name in conn.execute(query):
            labels[nid]["tags"].append(name)
            labels[nid]["tag_ids"].append(tid)
    return labels
