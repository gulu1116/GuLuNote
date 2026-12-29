from fastapi import Request
from fastapi.encoders import jsonable_encoder
from app.core.types import iso
from app.http import read_snapshot, write_command
from . import service


def register(app):
    db = app.state.db

    @app.get("/api/v1/writing/{nid}")
    def read(nid: str, request: Request):
        def snapshot(conn, lib):
            goal, rows = service.read(conn, lib, nid)
            return dict(
                goal=jsonable_encoder(dict(goal)) if goal else None,
                drafts=[
                    dict(r, created_at=iso(r["created_at"]), revision=str(r["revision"])) for r in rows
                ],
            )
        return read_snapshot(request, snapshot)

    @app.post("/api/v1/writing/{nid}")
    def modify(nid: str, cmd: service.Edit, request: Request):
        return write_command(
            request, cmd,
            lambda tx, note: service.submit(db, tx, note, cmd),
            read_guard=lambda tx: service.get_note(tx, nid, cmd),
        )
