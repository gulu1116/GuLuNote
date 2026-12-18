from datetime import date
from fastapi import Query, Request
from sqlalchemy import select

from app.core.errors import Problem, require
from app.infrastructure.uow import locked_tx, transact
from app.main import respond, response
from app.modules import features
from app.modules.notes import service as notes

from . import diary, service, access, inline, conversion
from .models import Attach, Create, Modify, Patch, Write
from .schema import period_bindings as p


def register(app):
    db = app.state.db

    def read(request, action):
        with db.gate.shared(), db.engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as conn:
            lib = db.identity(conn)
            return response(request, action(conn, lib), lib["epoch"])

    def write(request, cmd, action):
        return respond(request, transact(db, cmd, request.method + " " + request.url.path, action))

    @app.get("/api/v1/captures")
    def listing(request: Request, before: date | None = None, days: int = Query(30, ge=1, le=30),
                limit: int = 365, q: str = "", unprocessed: bool = False,
                manage: bool = False, trash: bool = False):
        def query(conn, lib):
            workflows = features.read(conn, lib)[0]
            require(workflows["capture_enabled"]["value"],
                    "FEATURE_DISABLED", "Enable capture first", 403)
            return service.timeline(db, conn, lib, workflows, before, days, limit, q, unprocessed, manage, trash)
        return read(request, query)

    @app.post("/api/v1/captures")
    def create(request: Request, cmd: Create):
        return write(request, cmd, lambda tx: service.create(db, tx, cmd))

    @app.patch("/api/v1/captures/{id}")
    def patch(request: Request, id: str, cmd: Patch):
        return write(request, cmd, lambda tx: service.mutate(db, tx, id, cmd, "edit"))

    @app.post("/api/v1/captures/{id}/time-preview")
    def time_preview(request: Request, id: str, cmd: Patch):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            access.permit(tx, "capture")
            verify(tx, cmd)
            row, state = service.original(db, tx, id, cmd)
            return response(request, service.time_preview(db, tx, row, state, cmd), tx.epoch)

    @app.post("/api/v1/captures/{id}/attach-day")
    def attach(request: Request, id: str, cmd: Attach):
        return write(request, cmd, lambda tx: service.mutate(db, tx, id, cmd, "attach-day"))

    @app.post("/api/v1/captures/{id}/trash")
    def trash(request: Request, id: str, cmd: Modify):
        return write(request, cmd, lambda tx: service.mutate(db, tx, id, cmd, "trash"))

    @app.post("/api/v1/captures/{id}/restore")
    def restore(request: Request, id: str, cmd: Modify):
        return write(request, cmd, lambda tx: service.mutate(db, tx, id, cmd, "restore"))

    def day_record(conn, lib, condition, *, existing=False):
        workflows = features.read(conn, lib)[0]
        if not existing:
            require(workflows["period_enabled"]["value"],
                    "FEATURE_DISABLED", "Enable day records first", 403)
        bound = conn.execute(select(p).where(p.c.library_id == lib["id"], p.c.kind == "day",
                                              condition)).mappings().first()
        if not bound:
            return dict(note_id=None, items=[])
        nid = bound["note_id"]
        try:
            note = notes.get(conn, lib["id"], nid)
        except Problem:
            return dict(note_id=None, items=[], projection_state="trashed")
        rows = diary.entries(conn, lib["id"], nid)
        return dict(note_id=nid, day_key=str(bound["day_key"]), revision=str(note["revision"]),
                    items=[service.display(db, conn, lib, row, workflows) for row in rows])

    @app.get("/api/v1/day-records/by-note/{id}")
    def by_note(request: Request, id: str):
        return read(request, lambda conn, lib: day_record(conn, lib, p.c.note_id == id, existing=True))

    @app.get("/api/v1/day-records/{day_key}")
    def day(request: Request, day_key: date):
        return read(request, lambda conn, lib: day_record(conn, lib, p.c.day_key == day_key))

    @app.post("/api/v1/day-records/{day_key}/open")
    def open_record(request: Request, day_key: date, cmd: Write):
        def action(tx):
            access.permit(tx, "period")
            bound = diary.open_day(tx, day_key)
            return dict(note_id=bound["note_id"], day_key=str(day_key))
        return write(request, cmd, action)

    from app.modules.reflection import routes as reflection
    reflection.register(app)
    inline.register(app)
    conversion.register(app)


def verify(tx, cmd):
    require((cmd.library_id, cmd.library_epoch) == (tx.lid, tx.epoch),
            "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
    require(cmd.authorization_version == str(tx.head["authorization_version"]),
            "AUTHORIZATION_CHANGED", "Check permissions", 403)
