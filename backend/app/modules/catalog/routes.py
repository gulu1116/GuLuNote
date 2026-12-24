from fastapi import Request
from sqlalchemy import select
from app.core.types import Command, Expected, Counter
from app.main import response, respond
from app.infrastructure.uow import transact
from .schema import sections, folders
from . import service


class NewFolder(Command):
    parent_id: str
    name: str


class Rename(Expected):
    name: str


class Move(Expected):
    target_parent_id: str
    expected_tree_revision: Counter


def register(app):
    db = app.state.db

    @app.get("/api/v1/sections")
    def roots(request: Request):
        with db.engine.connect() as c:
            lib = db.identity(c)
            data = [
                dict(r)
                for r in c.execute(
                    select(sections).where(sections.c.library_id == lib["id"])
                ).mappings()
            ]
        return response(request, {"items": data})

    @app.get("/api/v1/folders/{id}/children")
    def children(id: str, request: Request, cursor: str | None = None, limit: int = 30):
        from app.infrastructure.pagination import page
        from app.infrastructure.schema import heads

        with db.engine.connect() as c:
            lib = db.identity(c)
            service.folder(c, lib["id"], id)
            rows = [
                dict(r)
                for r in c.execute(
                    select(folders)
                    .where(folders.c.parent_id == id, folders.c.state == "active")
                    .order_by(folders.c.name_key_hash, folders.c.id)
                ).mappings()
            ]
            for r in rows:
                r["revision"] = str(r["revision"])
            rev = c.scalar(select(heads.c.tree_revision).where(heads.c.library_id == lib["id"]))
        return response(
            request,
            page(
                rows,
                cursor,
                limit,
                [id, str(rev)],
                (db.config.root / "secrets/session.key").read_bytes(),
            ),
        )

    @app.get("/api/v1/folders/{id}/impact")
    def impact(id: str, request: Request):
        from sqlalchemy import func
        from app.infrastructure.schema import heads
        from app.modules.notes.schema import notes
        from .schema import closure

        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            lid = db.identity(c)["id"]
            service.folder(c, lid, id)
            ids = select(closure.c.descendant_id).where(
                closure.c.library_id == lid, closure.c.ancestor_id == id)
            return response(request, {
                "tree_revision": str(c.scalar(select(heads.c.tree_revision).where(heads.c.library_id == lid))),
                "descendants": c.scalar(select(func.count()).select_from(ids.subquery())) - 1,
                "notes": c.scalar(select(func.count()).select_from(notes).where(notes.c.folder_id.in_(ids))),
            })

    @app.get("/api/v1/folders/{id}/path")
    def path(id: str, request: Request):
        with db.engine.connect() as c:
            data = service.path(c, db.identity(c)["id"], id)
        return response(request, {"items": data})

    @app.post("/api/v1/folders")
    def create(cmd: NewFolder, request: Request):
        return respond(
            request,
            transact(
                db, cmd, "POST /folders", lambda tx: service.create(tx, cmd.parent_id, cmd.name)
            ),
        )

    @app.put("/api/v1/folders/{id}/name")
    def rename(id: str, cmd: Rename, request: Request):
        return respond(
            request,
            transact(
                db, cmd, "PUT /folders/" + id + "/name", lambda tx: service.modify(tx, id, cmd)
            ),
        )

    @app.post("/api/v1/folders/{id}/move")
    def move(id: str, cmd: Move, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /folders/" + id + "/move",
                lambda tx: service.modify(tx, id, cmd, True),
            ),
        )
