"""Shared note listing, sidebar counts and bounded workbench reads."""
from sqlalchemy import bindparam, func, select
from app.modules.catalog.queries import blocked_descendants, tag_names
from app.modules.catalog.schema import folders, closure, sections
from .scope import in_folders
from .schema import notes
from . import read


def listing(lid, **filters):
    blocked = blocked_descendants().where(folders.c.library_id == lid)
    return in_folders(lid, notes.c.id, folders.c.section_id, **filters).where(
        folders.c.library_id == lid, notes.c.folder_id.not_in(blocked))


_COLUMNS = (*read.HEADER_COLUMNS, func.substring(notes.c.markdown, 1, 320).label("excerpt"))


def headers(window, *order, bounded=False):
    """Sort only identifiers before reading excerpts unless the requested IDs already fit."""
    ranked = window.order_by(*order)
    if bounded:
        return ranked.with_only_columns(*_COLUMNS, folders.c.section_id)
    page = ranked.subquery()
    return select(*_COLUMNS, page.c.section_id).join(page, page.c.id == notes.c.id).order_by(*order)


_VISIBLE = listing(bindparam("lid"))


def _section_totals(*dimensions):
    groups = sections.c.code, *dimensions
    return _VISIBLE.with_only_columns(*groups, func.count()).outerjoin(
        sections, sections.c.id == folders.c.section_id
    ).group_by(*groups)


SECTION_TOTALS = _section_totals().where(sections.c.code.is_not(None))
_HOME_TOTALS = _section_totals(notes.c.is_pinned)
_RECENT = headers(_VISIBLE.limit(6), func.coalesce(notes.c.content_updated_at, notes.c.updated_at).desc(),
                  notes.c.id.desc())
_PINNED = headers(_VISIBLE.where(notes.c.is_pinned.is_(True)).limit(6), notes.c.updated_at.desc(),
                  notes.c.id.desc())


def home(conn, library, tree):
    lid = library["id"]
    totals = dict(recent=0, pinned=0, inbox=0)
    has_pins = False
    for section, pinned, count in conn.execute(_HOME_TOTALS, {"lid": lid}):
        has_pins = has_pins or pinned
        # An orphan folder still contributes rows, but never a section count.
        if section is None:
            continue
        totals["recent"] += count
        if pinned:
            totals["pinned"] += count
        if section == "inbox":
            totals["inbox"] += count

    def six(statement):
        return [read.public(row, False) for row in conn.execute(statement, {"lid": lid}).mappings()]

    recent = six(_RECENT)
    pinned = six(_PINNED) if has_pins else []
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
