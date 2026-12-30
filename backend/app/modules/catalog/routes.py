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
            status = service.tree_status(c, db.identity(c)["id"], id)
            query = select(folders).where(
                folders.c.parent_id == id, folders.c.state == "active"
            ).order_by(folders.c.name_key_hash, folders.c.id)
            result = query_page(
                c, query, cursor, limit, [id, str(status.tree_revision)],
                (db.config.root / "secrets/session.key").read_bytes(),
            )
        result["items"] = [dict(r, revision=str(r["revision"])) for r in result["items"]]
        return response(request, result)

    @app.get("/api/v1/folders/{id}/impact")
    def impact(id: str, request: Request):
        with db.snapshot() as c:
            status = service.tree_status(c, db.identity(c)["id"], id, impact=True)
            return response(request, {
                "tree_revision": str(status.tree_revision),
                "descendants": status.folders - 1,
                "notes": status.notes,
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
