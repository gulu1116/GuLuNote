from fastapi import Request
from fastapi.encoders import jsonable_encoder
from app.infrastructure.uow import transact
from app.main import respond, response
from app.modules.notes import service as notes
from . import service


def register(app):
    db = app.state.db
    if service.deleted not in notes.delete_hooks:
        notes.delete_hooks.append(service.deleted)

    @app.get("/api/v1/writing/{nid}")
    def read(nid: str, request: Request):
        with (
            db.gate.shared(),
            db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        ):
            lib = db.identity(conn)
            return response(request, jsonable_encoder(service.read(conn, lib, nid)), lib["epoch"])

    @app.post("/api/v1/writing/{nid}")
    def modify(nid: str, cmd: service.Edit, request: Request):
        def guard(tx):
            service.enabled(tx.conn, tx.library)
            notes.get(tx.conn, tx.lid, nid)

        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /writing/" + nid,
                lambda tx: service.submit(db, tx, nid, cmd),
                read_guard=guard,
            ),
        )
