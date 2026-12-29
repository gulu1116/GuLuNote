from fastapi import Request
from sqlalchemy import select
from app.core.types import Command, Expected, Counter
from app.http import response, write_command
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
        from app.infrastructure.pagination import query_page

        with db.snapshot() as c:
            revision = service.tree_revision(c, db.identity(c)["id"], id)
            query = select(folders).where(
                folders.c.parent_id == id, folders.c.state == "active"
            ).order_by(folders.c.name_key_hash, folders.c.id)
            result = query_page(
                c, query, cursor, limit, [id, revision],
                (db.config.root / "secrets/session.key").read_bytes(),
            )
        result["items"] = [dict(r, revision=str(r["revision"])) for r in result["items"]]
        return response(request, result)

    @app.get("/api/v1/folders/{id}/impact")
    def impact(id: str, request: Request):
        from sqlalchemy import func
        from app.modules.notes.schema import notes
        from .schema import closure

        with db.snapshot() as c:
            lid = db.identity(c)["id"]
            revision = service.tree_revision(c, lid, id)
            ids = select(closure.c.descendant_id).where(
                closure.c.library_id == lid, closure.c.ancestor_id == id)
            return response(request, {
                "tree_revision": revision,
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
        return write_command(request, cmd, lambda tx: service.create(tx, cmd.parent_id, cmd.name))

    @app.put("/api/v1/folders/{id}/name")
    def rename(id: str, cmd: Rename, request: Request):
        return write_command(request, cmd, lambda tx: service.modify(tx, id, cmd))

    @app.post("/api/v1/folders/{id}/move")
    def move(id: str, cmd: Move, request: Request):
        return write_command(request, cmd, lambda tx: service.modify(tx, id, cmd, True))
