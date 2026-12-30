from fastapi import Request
from sqlalchemy import select, update, delete

from app.core.errors import require, require_revision
from app.core.types import Expected, uid, now, iso
from app.http import response, write_command
from .collections import Preview, Save, query
from .schema import collections


def current_revision(tx, id):
    return tx.require_row(
        collections, id, "合集不存在", columns=(collections.c.revision,)
    )["revision"]


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/collections")
    def listing(request: Request):
        with db.read_library() as (conn, lib):
            rows = conn.execute(
                select(collections)
                .where(collections.c.library_id == lib["id"])
                .order_by(collections.c.updated_at.desc())
            ).mappings()
            items = [dict(r, revision=str(r["revision"]), updated_at=iso(r["updated_at"])) for r in rows]
        return response(request, {"items": items})

    @app.post("/api/v1/ai/collections/preview")
    def preview(cmd: Preview, request: Request):
        with db.read_library() as (conn, lib):
            require(cmd.library_epoch == lib["epoch"] and cmd.library_id in (None, lib["id"]),
                    "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
            rows = [
                dict(id=nid, title=title, folder_id=fid, updated_at=iso(stamp))
                for nid, title, fid, stamp in conn.execute(query(conn, lib["id"], cmd.filters))
            ]
        return response(request, {"items": rows, "note_ids": [r["id"] for r in rows]})

    @app.post("/api/v1/ai/collections")
    def save(cmd: Save, request: Request):
        def action(tx):
            cmd.filters.check_folder(tx.conn, tx.lid)
            name = cmd.name.strip()
            require(name, "INVALID_INPUT", "请输入合集名称", 422)
            old = current_revision(tx, cmd.id) if cmd.id else 0
            require_revision(old, cmd.expected_revision, "合集已变化，请重新打开")
            id = cmd.id or uid()
            revision = old + 1
            values = dict(
                name=name, filters_json=cmd.filters.model_dump(exclude_none=True),
                revision=revision, updated_at=now()
            )
            tx.conn.execute(
                update(collections).where(collections.c.id == id).values(**values)
                if cmd.id
                else collections.insert().values(id=id, library_id=tx.lid, **values)
            )
            return {"id": id, "revision": str(revision)}

        return write_command(request, cmd, action)

    @app.post("/api/v1/ai/collections/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        def action(tx):
            require_revision(current_revision(tx, id), cmd.expected_revision, "合集已变化")
            tx.conn.execute(delete(collections).where(collections.c.id == id))
            return {"deleted": True}

        return write_command(request, cmd, action)
