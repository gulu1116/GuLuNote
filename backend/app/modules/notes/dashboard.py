"""Bounded workbench reads from one visible, unarchived snapshot."""
from sqlalchemy import func, select
from app.modules.catalog.queries import tag_names
from app.modules.catalog.schema import folders, closure, sections
from .schema import notes
from . import service


def home(conn, query, library, tree):
    lid = library["id"]
    totals = dict(recent=0, pinned=0, inbox=0)
    for section, pinned, count in conn.execute(
        query.with_only_columns(sections.c.code, notes.c.is_pinned, func.count())
        .join(sections, sections.c.id == folders.c.section_id)
        .group_by(sections.c.code, notes.c.is_pinned)
    ):
        totals["recent"] += count
        if pinned:
            totals["pinned"] += count
        if section == "inbox":
            totals["inbox"] += count

    def six(statement, stamp):
        return [service.public(row, False) for row in conn.execute(statement.order_by(
            stamp.desc(), notes.c.id.desc()).limit(6)).mappings()]

    recent = six(query, func.coalesce(notes.c.content_updated_at, notes.c.updated_at))
    pinned = six(query.where(notes.c.is_pinned.is_(True)), notes.c.updated_at) if recent else []
    rows = recent + pinned
    paths = {}
    if rows:
        for fid, name in conn.execute(
            select(closure.c.descendant_id, folders.c.name)
            .join(folders, folders.c.id == closure.c.ancestor_id)
            .where(closure.c.library_id == lid, folders.c.is_root.is_(False),
                   closure.c.descendant_id.in_({row["folder_id"] for row in rows}))
            .order_by(closure.c.depth.desc())
        ):
            paths.setdefault(fid, []).append(name)
    labels = tag_names(conn, (row["id"] for row in rows), link_library=lid)
    for row in rows:
        row["folder_path"] = paths.get(row["folder_id"], [])
        row["tags"] = labels[row["id"]]
    return dict(recent=recent, pinned=pinned, totals=totals, library_id=lid,
                library_epoch=library["epoch"], tree_revision=str(tree))
