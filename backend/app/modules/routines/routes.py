from datetime import date
from fastapi import Request, Query

from app.core.errors import require
from app.core.types import now
from app.http import read_response, write_command
from app.modules import features
from app.modules.tasks.dates import Clock
from . import focus, habits


def settings(conn, library, enabled, *fields):
    return features.require_local(conn, library, enabled, "请先在功能设置中开启该工具。", *fields)


def habit_context(conn, library, *extra):
    flags = settings(conn, library, "habits_enabled", "timezone", "period_enabled", *extra)
    return Clock(flags["timezone"], now()), flags


def board(request, read, *days):
    require(all(not d or 1001 <= d.year <= 9998 for d in days), "INVALID_DATE", "请检查日期。", 422)
    return read_response(request, read, snapshot=True)


def habit_command(request, cmd, change, *fields):
    def apply(tx):
        return change(tx, cmd, *habit_context(tx.conn, tx.library, *fields))

    return write_command(request, cmd, apply)


def register(app):
    @app.get("/api/v1/focus/targets")
    def targets(request: Request, q: str = Query("", max_length=512), target_id: str | None = None):
        def read(conn, lib):
            flags = settings(conn, lib, "focus_enabled", "projects_enabled")
            return focus.choices(conn, lib["id"], flags, q, target_id)

        return read_response(request, read)

    @app.get("/api/v1/focus")
    def timer(request: Request, day: date | None = None):
        def read(conn, lib):
            flags = settings(conn, lib, "focus_enabled", "timezone")
            clock = Clock(flags["timezone"], now())
            return dict(**clock.public(), **focus.snapshot(conn, lib, clock, day))

        return board(request, read, day)

    @app.post("/api/v1/focus")
    def control(cmd: focus.Timer, request: Request):
        def apply(tx):
            flags = settings(tx.conn, tx.library, "focus_enabled", "projects_enabled")
            return focus.change(tx, cmd, flags)

        return write_command(request, cmd, apply)

    @app.get("/api/v1/habits")
    def list_habits(request: Request, week: date | None = None, month: date | None = None):
        def read(conn, lib):
            clock, flags = habit_context(conn, lib, "projects_enabled")
            return dict(**clock.public(), **habits.snapshot(conn, lib, clock, flags, week, month))

        return board(request, read, week, month)

    @app.post("/api/v1/habits")
    def change(cmd: habits.Habit, request: Request):
        return habit_command(request, cmd, habits.change, "projects_enabled")

    @app.post("/api/v1/habits/diary")
    def journal(cmd: habits.Journal, request: Request):
        return habit_command(request, cmd, habits.journal)
