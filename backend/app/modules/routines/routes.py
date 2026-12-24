from datetime import date
from fastapi import Request, Query

from app.core.errors import require
from app.core.types import now
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules import features
from app.modules.tasks.dates import Clock
from . import focus, habits


def context(conn, library, name):
    flags = features.read(conn, library)[0]
    require(
        flags[name + "_enabled"]["value"], "FEATURE_DISABLED", "请先在功能设置中开启该工具。", 403
    )
    return Clock(flags["timezone"]["value"], now()), flags


def register(app):
    db = app.state.db

    @app.get("/api/v1/focus/targets")
    def targets(request: Request, q: str = Query("", max_length=512), target_id: str | None = None):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            _, flags = context(conn, lib, "focus")
            return response(request, focus.choices(conn, lib["id"], flags, q, target_id))

    @app.get("/api/v1/focus")
    def timer(request: Request, day: date | None = None):
        require(not day or 1001 <= day.year <= 9998, "INVALID_DATE", "请检查日期。", 422)
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            lib = db.identity(conn)
            clock, _ = context(conn, lib, "focus")
            return response(
                request, dict(**clock.public(), **focus.snapshot(conn, lib, clock, day))
            )

    @app.post("/api/v1/focus")
    def control(cmd: focus.Timer, request: Request):
        def apply(tx):
            _, flags = context(tx.conn, tx.library, "focus")
            return focus.change(tx, cmd, flags)

        return respond(request, transact(db, cmd, "POST /focus", apply))

    @app.get("/api/v1/habits")
    def list_habits(request: Request, week: date | None = None, month: date | None = None):
        require(
            all(not d or 1001 <= d.year <= 9998 for d in (week, month)),
            "INVALID_DATE",
            "请检查日期。",
            422,
        )
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            lib = db.identity(conn)
            clock, flags = context(conn, lib, "habits")
            return response(
                request,
                dict(**clock.public(), **habits.snapshot(conn, lib, clock, flags, week, month)),
            )

    @app.post("/api/v1/habits")
    def change(cmd: habits.Habit, request: Request):
        def apply(tx):
            return habits.change(tx, cmd, *context(tx.conn, tx.library, "habits"))

        return respond(request, transact(db, cmd, "POST /habits", apply))

    @app.post("/api/v1/habits/diary")
    def journal(cmd: habits.Journal, request: Request):
        def apply(tx):
            return habits.journal(tx, cmd, *context(tx.conn, tx.library, "habits"))

        return respond(request, transact(db, cmd, "POST /habits/diary", apply))
