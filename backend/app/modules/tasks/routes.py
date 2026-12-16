from datetime import date, datetime
from typing import Literal, Any
from zoneinfo import ZoneInfo
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update, func
from app.core.types import Command, Expected, Input, now
from app.core.errors import require
from app.infrastructure.uow import transact
from app.infrastructure.schema import settings
from app.main import response, respond
from app.core.errors import Problem
from .schema import tasks
from app.infrastructure.edit import task_proof, check
from . import links, service


class New(Command):
    title: str = Field(max_length=512)
    description: str = ""
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    due_date: date | None = None
    note_ids: list[str] = []


class Fields(Input):
    title: str | None = Field(default=None, max_length=512)
    description: str | None = None
    plan_kind: Literal["none", "day", "week", "month", "year"] | None = None
    plan_start: date | None = None
    due_date: date | None = None


class Edit(Fields, Expected):
    note_ids: list[str] = []


class Patch(Expected):
    fields: Fields = Field(default_factory=Fields)
    add_note_ids: list[str] = []
    remove_note_ids: list[str] = []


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
                    rows.append(t)
            rows = links.signed_rows(db, c, library, rows)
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

    @app.get("/api/v1/tasks/{id}")
    def detail(id: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            library = db.identity(conn)
            row = service.find(conn, library["id"], id)
            return response(request, links.signed_rows(db, conn, library, [row])[0])

    def signed(tx, id, removed=()):
        row = service.find(tx.conn, tx.lid, id)
        result = links.signed_rows(db, tx.conn, tx.library, [row])[0]
        result["note_task_counts"] = links.counts(tx, set(result["note_ids"]).union(removed))
        return result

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

    def modify(id, cmd, request, *, patch):
        def execute(tx):
            old = service.find(tx.conn, tx.lid, id)
            check(cmd, task_proof(db, tx.conn, tx.library, old), cmd.expected_revision)
            service.edit(tx, old, cmd, patch=patch)
            return signed(tx, id, cmd.remove_note_ids if patch else ())

        route = ("PATCH" if patch else "PUT") + " /tasks/" + id
        return respond(request, transact(db, cmd, route, execute))

    @app.put("/api/v1/tasks/{id}")
    def edit(id: str, cmd: Edit, request: Request):
        return modify(id, cmd, request, patch=False)

    @app.patch("/api/v1/tasks/{id}")
    def patch_task(id: str, cmd: Patch, request: Request):
        return modify(id, cmd, request, patch=True)

    def change(tx, id, cmd):
        t = service.find(tx.conn, tx.lid, id)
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
