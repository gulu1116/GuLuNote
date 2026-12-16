from datetime import date, datetime
from typing import Literal, Any
from zoneinfo import ZoneInfo
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update, func
from app.core.types import Command, Expected, Counter, now
from app.core.errors import require
from app.infrastructure.uow import transact
from app.infrastructure.schema import settings
from app.main import response, respond
from app.core.errors import Problem
from .schema import tasks
from app.infrastructure.edit import task_proof, check
from . import service


class New(Command):
    title: str = Field(max_length=512)
    description: str = ""
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    due_date: date | None = None
    note_ids: list[str] = []


class Edit(New):
    expected_revision: Counter


class Complete(Expected):
    completed: bool


class Setting(Expected):
    value: Any


DEFAULTS = {
    "version_limit": 20,
    "trash_retention_days": 0,
    "attachment_max_bytes": 5242880,
    "timezone": "Asia/Shanghai",
    "video_extensions": [".mp4", ".webm"],
}


def register(app):
    db = app.state.db

    @app.get("/api/v1/tasks")
    def listing(
        request: Request,
        view: Literal["all", "none", "day", "week", "month", "year"] = "all",
        anchor_date: date | None = None,
        completed: bool | None = None,
        q: str = "",
        cursor: str | None = None,
        limit: int = 30,
    ):
        from app.infrastructure.pagination import page

        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            library = db.identity(c)
            lid = library["id"]
            timezone = (
                c.scalar(
                    select(settings.c.value_json).where(
                        settings.c.library_id == lid, settings.c.key == "timezone"
                    )
                )
                or DEFAULTS["timezone"]
            )
            anchor = anchor_date or datetime.now(ZoneInfo(timezone)).date()
            rows = []
            for t in c.execute(
                select(tasks)
                .where(tasks.c.library_id == lid)
                .order_by(tasks.c.updated_at.desc(), tasks.c.id)
            ).mappings():
                if completed is not None and bool(t["completed_at"]) != completed:
                    continue
                if q.casefold() not in (t["title"] + " " + t["description"]).casefold():
                    continue
                if service.in_view(t, view, anchor):
                    item = service.public(t)
                    item.update(task_proof(db, c, library, t))
                    rows.append(item)
        return response(
            request,
            page(
                rows,
                cursor,
                limit,
                [view, str(anchor_date), completed, q, [(r["id"], r["revision"]) for r in rows]],
                (db.config.root / "secrets/session.key").read_bytes(),
            ),
        )

    def signed(tx, id):
        row = (
            tx.conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(row, "NOT_FOUND", "Task not found", 404)
        return task_proof(db, tx.conn, tx.library, row)

    @app.post("/api/v1/tasks")
    def create(cmd: New, request: Request):
        return respond(
            request,
            transact(db, cmd, "POST /tasks", lambda tx: signed(tx, service.save(tx, cmd)["id"])),
        )

    def refresh(tx):
        raise Problem(
            "REVISION_CONFLICT",
            "Keep your input and refresh before editing",
            details={"recovery": "refresh"},
        )

    @app.put("/api/v1/tasks/{id}")
    def edit(id: str, cmd: Edit, request: Request):
        def execute(tx):
            current = signed(tx, id)
            check(cmd, current, cmd.expected_revision)
            service.save(tx, cmd, id)
            return signed(tx, id)

        return respond(request, transact(db, cmd, "PUT /tasks/" + id, execute))

    def change(tx, id, cmd):
        t = (
            tx.conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(t, "NOT_FOUND", "Task not found", 404)
        rev = t["revision"]
        check(cmd, task_proof(db, tx.conn, tx.library, t), cmd.expected_revision)
        if bool(t["completed_at"]) != cmd.completed:
            stamp = now()
            tx.conn.execute(
                update(tasks)
                .where(tasks.c.id == id)
                .values(
                    completed_at=stamp if cmd.completed else None,
                    revision=rev + 1,
                    updated_at=stamp,
                )
            )
            tx.event(
                "task",
                id,
                "complete" if cmd.completed else "reopen",
                rev,
                rev + 1,
                delta={"completed": cmd.completed},
                due_date=t["due_date"],
                at=stamp,
            )
            rev += 1
            tx.change("task", id, rev)
        return signed(tx, id)

    @app.put("/api/v1/tasks/{id}/completion")
    def completion(id: str, cmd: Complete, request: Request):
        return respond(
            request,
            transact(db, cmd, "PUT /tasks/" + id + "/completion", lambda tx: change(tx, id, cmd)),
        )

    @app.post("/api/v1/tasks/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        return respond(
            request,
            transact(db, cmd, "POST /tasks/" + id + "/delete", refresh),
        )

    @app.get("/api/v1/settings")
    def get_settings(request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            values = {
                k: {"value": v, "revision": "0", "source": "default"} for k, v in DEFAULTS.items()
            }
            for r in c.execute(select(settings).where(settings.c.library_id == lid)).mappings():
                values[r["key"]] = {
                    "value": r["value_json"],
                    "revision": str(r["revision"]),
                    "source": "saved",
                }
        return response(request, values)

    @app.put("/api/v1/settings/{key}")
    def put_setting(key: str, cmd: Setting, request: Request):
        return respond(request, transact(db, cmd, "PUT /settings/" + key, refresh))

    @app.get("/api/v1/dashboard/summary")
    def dashboard(request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            count = c.scalar(
                select(func.count())
                .select_from(tasks)
                .where(tasks.c.library_id == lid, tasks.c.completed_at.is_(None))
            )
        return response(request, {"incomplete_tasks": count})
