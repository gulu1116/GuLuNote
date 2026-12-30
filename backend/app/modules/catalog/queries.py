from sqlalchemy import select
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
