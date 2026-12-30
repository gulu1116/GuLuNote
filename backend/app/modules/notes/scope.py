"""Shared note scope rules for search, AI evidence and saved card membership."""

from sqlalchemy import select
from app.core.errors import require
from app.modules.catalog.queries import descendants, folder, tagged_notes
from app.modules.catalog.schema import folders
from .schema import notes
from .read import active_notes, require_notes

_FIELDS = {
    "all": {"kind"},
    "section": {"kind", "section_id"},
    "folder": {"kind", "folder_id"},
    "selected_notes": {"kind", "note_ids"},
}


def in_folders(lid, *columns, section_id=None, folder_id=None, favorite=False, tag_id=None,
               archived=False, include_archived=False):
    """Same filters for listing and selection. Only the list excludes blocked ancestors up front."""
    q = select(*columns).join(folders, folders.c.id == notes.c.folder_id).where(
        notes.c.library_id == lid, notes.c.state == "active", folders.c.state == "active")
    if archived or not include_archived:
        q = q.where(notes.c.archived_at.is_not(None) if archived else notes.c.archived_at.is_(None))
    if section_id:
        q = q.where(folders.c.section_id == section_id)
    if folder_id:
        q = q.where(notes.c.folder_id == folder_id)
    if favorite:
        q = q.where(notes.c.is_favorite.is_(True))
    if tag_id:
        q = q.where(notes.c.id.in_(tagged_notes(tag_id, link_library=lid)))
    return q


def validate_scope(scope):
    require(isinstance(scope, dict), "INVALID_INPUT", "检索范围无效", 422)
    kind = scope.get("kind", "all")
    require(isinstance(kind, str) and kind in _FIELDS, "INVALID_INPUT", "检索范围无效", 422)
    require(set(scope) - {"include_archived"} == _FIELDS[kind],
            "INVALID_INPUT", "检索范围字段不匹配", 422)
    require(type(scope.get("include_archived", True)) is bool, "INVALID_INPUT", "归档筛选无效", 422)
    if kind in {"folder", "section"}:
        require(isinstance(scope[kind + "_id"], str), "INVALID_INPUT", "范围身份无效", 422)
    elif kind == "selected_notes":
        ids = scope["note_ids"]
        require(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids),
                "INVALID_INPUT", "请选择有效笔记", 422)


def scope_query(c, lid, scope, *, include_blocked=False):
    validate_scope(scope)
    kind = scope["kind"]
    # Explicit IDs are checked against the entire folder chain by require_notes.
    q = active_notes(lid, include_archived=scope.get("include_archived", True),
                     include_blocked=include_blocked or kind == "selected_notes")
    if kind == "folder":
        fid = scope["folder_id"]
        folder(c, lid, fid)
        return q.where(notes.c.folder_id.in_(descendants(lid, fid)))
    if kind == "section":
        return q.where(notes.c.folder_id.in_(select(folders.c.id).where(
            folders.c.library_id == lid, folders.c.section_id == scope["section_id"]
        )))
    if kind == "selected_notes":
        ids = scope["note_ids"]
        require_notes(c, lid, *ids)
        return q.where(notes.c.id.in_(ids))
    return q
