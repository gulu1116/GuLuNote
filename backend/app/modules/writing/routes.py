from fastapi import Request
from fastapi.encoders import jsonable_encoder
from app.http import response, write_command
from . import service


def register(app):
    db = app.state.db

    @app.get("/api/v1/writing/{nid}")
    def read(nid: str, request: Request):
        with (
            db.gate.shared(),
            db.snapshot() as conn,
        ):
            lib = db.identity(conn)
            return response(request, jsonable_encoder(service.read(conn, lib, nid)), lib["epoch"])

    @app.post("/api/v1/writing/{nid}")
    def modify(nid: str, cmd: service.Edit, request: Request):
        return write_command(
            request, cmd,
            lambda tx, note: service.submit(db, tx, note, cmd),
            read_guard=lambda tx: service.get_note(tx.conn, tx.library, nid),
        )
