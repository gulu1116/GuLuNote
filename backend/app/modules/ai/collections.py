"""Whitelisted saved queries; AI may propose filters but never executable queries."""

from datetime import timedelta
from typing import Literal
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import select, update, delete, exists
from app.core.types import Command, Expected, Counter, uid, now, iso
from app.core.errors import require
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules.notes.schema import notes
from app.modules.catalog.schema import folders, sections, tags, note_tags, closure
from app.modules.catalog.service import folder
from app.modules.tasks.schema import tasks, task_links
from .schema import collections


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: Literal["work", "study", "life", "inbox"] | None = None
    folder_id: str | None = None
    tag: str | None = Field(default=None, max_length=128)
    days: StrictInt | None = Field(default=None, ge=1, le=3650)
    pending_task: StrictBool | None = None


def query(conn, lid, filters, *, at=None):
    f = Filters.model_validate(filters)
    q = select(notes.c.id, notes.c.title, notes.c.folder_id, notes.c.updated_at).where(
        notes.c.library_id == lid, notes.c.state == "active"
    )
    if f.section:
        q = q.where(
            notes.c.folder_id.in_(
                select(folders.c.id)
                .join(sections, sections.c.id == folders.c.section_id)
                .where(sections.c.code == f.section)
            )
        )
    if f.folder_id:
        folder(conn, lid, f.folder_id)
        q = q.where(
            notes.c.folder_id.in_(
                select(closure.c.descendant_id).where(closure.c.ancestor_id == f.folder_id)
            )
        )
    if f.tag:
        q = q.where(
            notes.c.id.in_(
                select(note_tags.c.note_id)
                .join(tags, tags.c.id == note_tags.c.tag_id)
                .where(tags.c.library_id == lid, tags.c.name == f.tag)
            )
        )
    if f.days:
        q = q.where(notes.c.updated_at >= (at or now()) - timedelta(days=f.days))
    if f.pending_task is not None:
        pending = exists(
            select(tasks.c.id)
            .join(task_links, task_links.c.task_id == tasks.c.id)
            .where(
                tasks.c.library_id == lid,
                tasks.c.completed_at.is_(None),
                task_links.c.note_id == notes.c.id,
                task_links.c.is_broken.is_(False),
            )
        )
        q = q.where(pending if f.pending_task else ~pending)
    # Hidden/deleting ancestors cannot be used to widen a saved collection.
    blocked = (
        select(closure.c.descendant_id)
        .join(folders, folders.c.id == closure.c.ancestor_id)
        .where(folders.c.library_id == lid, folders.c.state != "active")
    )
    return q.where(notes.c.folder_id.not_in(blocked)).order_by(
        notes.c.updated_at.desc(), notes.c.id
    )


class Save(Command):
    id: str | None = None
    expected_revision: Counter = "0"
    name: str = Field(min_length=1, max_length=128)
    filters: Filters


class Preview(Command):
    filters: Filters


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/collections")
    def listing(request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            items = [
                dict(r)
                for r in conn.execute(
                    select(collections)
                    .where(collections.c.library_id == lid)
                    .order_by(collections.c.updated_at.desc())
                ).mappings()
            ]
        for r in items:
            r["revision"] = str(r["revision"])
            r["updated_at"] = iso(r["updated_at"])
        return response(request, {"items": items})

    @app.post("/api/v1/ai/collections/preview")
    def preview(cmd: Preview, request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            rows = [
                dict(r)
                for r in conn.execute(
                    query(conn, lid, cmd.filters.model_dump(exclude_none=True))
                ).mappings()
            ]
        for r in rows:
            r["updated_at"] = iso(r["updated_at"])
        return response(request, {"items": rows, "note_ids": [r["id"] for r in rows]})

    @app.post("/api/v1/ai/collections")
    def save(cmd: Save, request: Request):
        def action(tx):
            filters = cmd.filters.model_dump(exclude_none=True)
            query(tx.conn, tx.lid, filters)
            require(cmd.name.strip(), "INVALID_INPUT", "请输入合集名称", 422)
            old = (
                tx.conn.execute(
                    select(collections).where(
                        collections.c.id == cmd.id, collections.c.library_id == tx.lid
                    )
                )
                .mappings()
                .first()
                if cmd.id
                else None
            )
            require(not cmd.id or old, "NOT_FOUND", "合集不存在", 404)
            require(
                int(cmd.expected_revision) == (old["revision"] if old else 0),
                "REVISION_CONFLICT",
                "合集已变化，请重新打开",
            )
            id = cmd.id or uid()
            revision = old["revision"] + 1 if old else 1
            values = dict(
                name=cmd.name.strip(), filters_json=filters, revision=revision, updated_at=now()
            )
            tx.conn.execute(
                update(collections).where(collections.c.id == id).values(**values)
                if old
                else collections.insert().values(id=id, library_id=tx.lid, **values)
            )
            return {"id": id, "revision": str(revision)}

        return respond(request, transact(db, cmd, "POST /ai/collections", action))

    @app.post("/api/v1/ai/collections/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        def action(tx):
            row = (
                tx.conn.execute(
                    select(collections).where(
                        collections.c.id == id, collections.c.library_id == tx.lid
                    )
                )
                .mappings()
                .first()
            )
            require(row, "NOT_FOUND", "合集不存在", 404)
            require(
                row["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "合集已变化"
            )
            tx.conn.execute(delete(collections).where(collections.c.id == id))
            return {"deleted": True}

        return respond(request, transact(db, cmd, f"POST /ai/collections/{id}/delete", action))
