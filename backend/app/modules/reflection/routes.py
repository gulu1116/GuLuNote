from datetime import date

from fastapi import Request
from app.infrastructure.uow import transact
from app.main import respond, response
from . import periods


def register(app):
    db = app.state.db

    def read(request, action):
        with (
            db.gate.shared(),
            db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        ):
            lib = db.identity(conn)
            return response(request, action(conn, lib), lib["epoch"])

    @app.get("/api/v1/periods/{kind}/{day}")
    def preview(request: Request, kind: periods.Kind, day: date):
        return read(request, lambda conn, lib: periods.preview(db, conn, lib, kind, day))

    @app.post("/api/v1/periods/{kind}/{day}")
    def period(request: Request, kind: periods.Kind, day: date, cmd: periods.Open):
        return respond(
            request,
            transact(
                db,
                cmd,
                f"POST /periods/{kind}/{day}",
                lambda tx: periods.change(db, tx, cmd, kind, day),
            ),
        )

    @app.get("/api/v1/reports")
    def reports(request: Request, start: date | None = None, end: date | None = None):
        from .reports import snapshot

        return read(request, lambda conn, lib: snapshot(conn, lib, start, end))

    @app.get("/api/v1/reports/time")
    def time_stats(request: Request, start: date, end: date):
        from .activity import stats

        return read(request, lambda conn, lib: stats(conn, lib, start, end))

    @app.get("/api/v1/reports/week")
    def week_stats(request: Request):
        from .reports import week

        return read(request, week)
