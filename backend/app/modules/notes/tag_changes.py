"""标签变更固定全库影响范围，不改写笔记正文。"""
from itertools import batched
from typing import Literal

from fastapi import Request
from sqlalchemy import delete, literal, select, update

from app.core.errors import require
from app.core.types import Expected, digest, name_parts
from app.http import write_command
from app.modules.catalog.schema import tags, note_tags
from .schema import notes


class TagChange(Expected):
    action: Literal["merge", "rename", "delete"]
    target: str = ""
    confirmation: str | None = None


def _tag(tx, tid):
    return tx.conn.execute(select(tags.c.id, tags.c.name, tags.c.revision).where(
        tags.c.library_id == tx.lid, tags.c.id == tid)).first()


def _remove(tx, tid):
    tx.conn.execute(delete(note_tags).where(note_tags.c.tag_id == tid))
    tx.conn.execute(delete(tags).where(tags.c.id == tid))
    tx.change("tag", tid, 0, "delete")


def delete_tag(tx, tid, cmd):
    """The legacy endpoint publishes only the tag deletion."""
    tag = _tag(tx, tid)
    require(tag, "NOT_FOUND", "标签不存在", 404)
    require(tag.revision == int(cmd.expected_revision), "REVISION_CONFLICT", "标签已变化")
    ids = select(note_tags.c.note_id).where(note_tags.c.tag_id == tid)
    tx.conn.execute(update(notes).where(notes.c.id.in_(ids)).values(revision=notes.c.revision + 1))
    _remove(tx, tid)
    tx.head["search_revision"] += 1
    return {"id": tid}


def apply(tx, tid, cmd):
    tag = _tag(tx, tid)
    require(tag and str(tag.revision) == cmd.expected_revision, "REVISION_CONFLICT", "Refresh the tag list")
    target = None
    if cmd.action != "delete":
        name, key, hashed = name_parts(cmd.target, 128)
        target = tx.conn.execute(select(tags.c.id, tags.c.revision).where(
            tags.c.library_id == tx.lid, tags.c.name_key_hash == hashed)).first()
        same = target and target.id == tag.id
        if cmd.action == "merge":
            require(target and not same, "INVALID_INPUT", "Choose another existing tag", 422)
        else:
            require(not target or same, "NAME_CONFLICT", "Choose merge to combine tags")
    linked = select(notes.c.id, notes.c.revision).join(
        note_tags, note_tags.c.note_id == notes.c.id).where(
        note_tags.c.tag_id == tid, notes.c.library_id == tx.lid).order_by(notes.c.id)
    rows = [tuple(r) for r in tx.conn.execute(linked)]
    token = digest([tx.lid, tx.epoch, tid, cmd.action, cmd.target, cmd.expected_revision,
                    tuple(target) if target else None, rows])
    if not cmd.confirmation:
        return {"confirmation": token, "notes": len(rows), "name": tag.name}
    require(token == cmd.confirmation, "PREVIEW_CHANGED", "Recheck affected notes")
    if cmd.action == "rename":
        tx.conn.execute(update(tags).where(tags.c.id == tid).values(
            name=name, name_key=key, name_key_hash=hashed, revision=tag.revision + 1))
        tx.change("tag", tid, tag.revision + 1)
    else:
        if cmd.action == "merge" and rows:
            existing = note_tags.alias()
            additions = linked.outerjoin(existing, (existing.c.note_id == notes.c.id) &
                                         (existing.c.tag_id == target.id)).where(existing.c.note_id.is_(None))
            tx.conn.execute(note_tags.insert().from_select(
                ["library_id", "note_id", "tag_id"],
                additions.with_only_columns(notes.c.library_id, notes.c.id, literal(target.id))))
        _remove(tx, tid)
    for batch in batched(rows, 256):
        ids = [nid for nid, _ in batch]
        tx.conn.execute(update(notes).where(notes.c.id.in_(ids)).values(revision=notes.c.revision + 1))
    # Buffer fewer events than IDs. Each event carries its timestamps and revision pair.
    delta = {"action": cmd.action, "previous": tag.name, "target": cmd.target}
    for batch in batched(rows, 32):
        with tx.batch_log():
            for nid, revision in batch:
                tx.change("note", nid, revision + 1)
                tx.event("note", nid, "tags", revision, revision + 1, delta=delta)
    tx.head["search_revision"] += 1
    return {"notes": len(rows)}


def register(app):
    @app.post("/api/v1/tags/{id}/changes")
    def change(id: str, cmd: TagChange, request: Request):
        return write_command(request, cmd, lambda tx: apply(tx, id, cmd))
