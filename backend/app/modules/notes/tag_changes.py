"""标签变更固定全库影响范围，不改写笔记正文。"""
from typing import Literal

from fastapi import Request
from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import Expected, digest, name_parts
from app.infrastructure.uow import transact
from app.main import respond
from app.modules.catalog.schema import tags, note_tags
from .schema import notes


class TagChange(Expected):
    action: Literal["merge", "rename", "delete"]
    target: str = ""
    confirmation: str | None = None


def apply(tx, tid, cmd):
    row = tx.conn.execute(select(tags).where(
        tags.c.library_id == tx.lid, tags.c.id == tid)).mappings().first()
    require(row and str(row["revision"]) == cmd.expected_revision,
            "REVISION_CONFLICT", "Refresh the tag list")
    target = None
    if cmd.action != "delete":
        name, key, hashed = name_parts(cmd.target, 128)
        target = tx.conn.execute(select(tags.c.id, tags.c.revision).where(
            tags.c.library_id == tx.lid, tags.c.name_key_hash == hashed)).first()
        if cmd.action == "merge":
            require(target and target.id != tid, "INVALID_INPUT", "Choose another existing tag", 422)
        else:
            require(not target or target.id == tid, "NAME_CONFLICT", "Choose merge to combine tags")
    rows = tx.conn.execute(select(notes.c.id, notes.c.revision).join(
        note_tags, note_tags.c.note_id == notes.c.id).where(
        note_tags.c.tag_id == tid, notes.c.library_id == tx.lid).order_by(notes.c.id)).all()
    token = digest([tx.lid,tx.epoch,tid,cmd.action,cmd.target,cmd.expected_revision,
                    list(target) if target else None,[list(r) for r in rows]])
    if not cmd.confirmation:
        return {"confirmation": token, "notes": len(rows), "name": row["name"]}
    require(token == cmd.confirmation, "PREVIEW_CHANGED", "Recheck affected notes")
    if cmd.action == "rename":
        tx.conn.execute(update(tags).where(tags.c.id == tid).values(
            name=name, name_key=key, name_key_hash=hashed, revision=row["revision"]+1))
        tx.change("tag", tid, row["revision"]+1)
    else:
        if cmd.action == "merge":
            existing = set(tx.conn.scalars(select(note_tags.c.note_id).where(
                note_tags.c.tag_id == target.id)))
            additions = [dict(library_id=tx.lid, note_id=nid, tag_id=target.id)
                         for nid, _ in rows if nid not in existing]
            if additions:
                tx.conn.execute(note_tags.insert(), additions)
        tx.conn.execute(delete(note_tags).where(note_tags.c.tag_id == tid))
        tx.conn.execute(delete(tags).where(tags.c.id == tid))
        tx.change("tag", tid, 0, "delete")
    for nid, revision in rows:
        tx.conn.execute(update(notes).where(notes.c.id == nid).values(revision=revision+1))
        tx.change("note", nid, revision+1)
        tx.event("note", nid, "tags", revision, revision+1,
                 delta={"action":cmd.action,"previous":row["name"],"target":cmd.target})
    tx.head["search_revision"] += 1
    return {"notes":len(rows)}


def register(app):
    @app.post("/api/v1/tags/{id}/changes")
    def change(id: str, cmd: TagChange, request: Request):
        return respond(request, transact(app.state.db, cmd, f"POST /tags/{id}/changes",
                                         lambda tx: apply(tx, id, cmd)))
