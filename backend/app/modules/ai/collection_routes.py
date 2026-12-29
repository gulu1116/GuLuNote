from fastapi import Request
from sqlalchemy import select, update, delete

from app.core.errors import require
from app.core.types import Expected, uid, now, iso
from app.http import response, write_command
from .collections import Preview, Save, query
from .schema import collections


def current_revision(tx, id):
    revision = tx.conn.scalar(select(collections.c.revision).where(
        collections.c.id == id, collections.c.library_id == tx.lid
    ))
    require(revision is not None, "NOT_FOUND", "合集不存在", 404)
    return revision


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/collections")
    def listing(request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            rows = conn.execute(
                select(collections)
                .where(collections.c.library_id == lid)
                .order_by(collections.c.updated_at.desc())
            ).mappings()
            items = [dict(r, revision=str(r["revision"]), updated_at=iso(r["updated_at"])) for r in rows]
        return response(request, {"items": items})

    @app.post("/api/v1/ai/collections/preview")
    def preview(cmd: Preview, request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            rows = [
                dict(id=nid, title=title, folder_id=fid, updated_at=iso(stamp))
                for nid, title, fid, stamp in conn.execute(query(conn, lid, cmd.filters))
            ]
        return response(request, {"items": rows, "note_ids": [r["id"] for r in rows]})

    @app.post("/api/v1/ai/collections")
    def save(cmd: Save, request: Request):
        def action(tx):
            cmd.filters.check_folder(tx.conn, tx.lid)
            name = cmd.name.strip()
            require(name, "INVALID_INPUT", "请输入合集名称", 422)
            old = current_revision(tx, cmd.id) if cmd.id else 0
            require(
                int(cmd.expected_revision) == old,
                "REVISION_CONFLICT",
                "合集已变化，请重新打开",
            )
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
            require(
                current_revision(tx, id) == int(cmd.expected_revision),
                "REVISION_CONFLICT", "合集已变化"
            )
            tx.conn.execute(delete(collections).where(collections.c.id == id))
            return {"deleted": True}

        return write_command(request, cmd, action)
