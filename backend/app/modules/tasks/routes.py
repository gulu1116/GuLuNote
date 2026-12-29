from datetime import date
from typing import Literal, Any
from fastapi import Request
from pydantic import Field
from app.modules.properties import TextFields
from app.modules import features
from app.modules.reminders.service import Rule

from app.core.types import Command, Expected, Input
from app.core.errors import Problem, require
from app.infrastructure.uow import transact
from app.infrastructure.uow import locked_tx
from app.main import response, respond

from app.infrastructure.edit import check
from . import actions, dates, links, schedule, service
from .listing import page


class Timing(Input):
    reminders: list[Rule] | None = Field(default=None, max_length=12)
    reminder_ids: list[str] = Field(default_factory=list, max_length=12)
    start_at: str | None = None
    end_at: str | None = None
    status: Literal["Todo", "Doing"] | None = None
    task_type: Literal["todo", "schedule"] = "todo"
    priority: Literal["low", "normal", "high"] = "normal"


class New(Timing, Command):
    title: str = Field(max_length=512)
    description: str = ""
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    due_date: date | None = None
    note_ids: list[str] = []


class Fields(Timing):
    title: str | None = Field(default=None, max_length=512)
    description: str | None = None
    plan_kind: Literal["none", "day", "week", "month", "year"] | None = None
    plan_start: date | None = None
    due_date: date | None = None


class Edit(Fields, Expected):
    note_ids: list[str] = []


class PatchFields(Fields, TextFields):
    pass


class Patch(Expected):
    fields: PatchFields = Field(default_factory=PatchFields)
    add_note_ids: list[str] = []
    remove_note_ids: list[str] = []
    archive_day_a: bool = False
    restore_day_a_event_id: str | None = None
    preview_token: str | None = None


class Cancel(Expected):
    reason: str | None = Field(None, max_length=4096)


class Undo(Expected):
    event_id: str


class Complete(Expected):
    completed: bool


class Setting(Expected):
    value: Any


def register(app):
    from app.modules import workspace_settings

    workspace_settings.register(app)
    actions.register(app)
    db = app.state.db

    @app.get("/api/v1/tasks")
    def listing(
        request: Request,
        view: Literal["all", "none", "day", "week", "month", "year"] = "all",
        anchor_date: date | None = None,
        completed: bool | None = None,
        q: str = "",
        state: Literal["active", "cancelled", "trash"] = "active",
        priority: Literal["low", "normal", "high"] | None = None,
        note_id: str | None = None,
        cursor: str | None = None,
        limit: int = 30,
    ):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            return response(request, page(db, c, view, anchor_date, completed, q, note_id,
                                          cursor, limit, state, priority))

    @app.get("/api/v1/tasks/{id}")
    def detail(id: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            library = db.identity(conn)
            row = service.find(conn, library["id"], id)
            return response(request, {**links.signed_rows(db, conn, library, [row])[0],
                                      **dates.Clock.read(conn, library).public()})

    @app.post("/api/v1/tasks")
    def create(cmd: New, request: Request):
        return respond(
            request,
            transact(db, cmd, "POST /tasks", lambda tx: links.signed(db, tx, service.save(tx, cmd)["id"])),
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
            check(cmd, links.task_proof(db, tx.conn, tx.library, old), cmd.expected_revision)
            service.edit(tx, old, cmd, patch=patch, db=db)
            return links.signed(db, tx, id, cmd.remove_note_ids if patch else ())

        route = ("PATCH" if patch else "PUT") + " /tasks/" + id
        return respond(request, transact(db, cmd, route, execute))

    @app.put("/api/v1/tasks/{id}")
    def edit(id: str, cmd: Edit, request: Request):
        return modify(id, cmd, request, patch=False)

    @app.patch("/api/v1/tasks/{id}")
    def patch_task(id: str, cmd: Patch, request: Request):
        return modify(id, cmd, request, patch=True)

    @app.post("/api/v1/tasks/{id}/schedule-preview")
    def schedule_preview(id: str, cmd: Patch, request: Request):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            old = service.find(conn, tx.lid, id)
            require(cmd.library_epoch == tx.epoch and not old["cancelled_at"] and not old["trashed_at"],
                    "REVISION_CONFLICT", "Refresh the task")
            check(cmd, links.task_proof(db, conn, tx.library, old), cmd.expected_revision)
            return response(request, schedule.preview(db, tx, old, cmd), tx.epoch)

    def transition(request, id, cmd, action):
        def execute(tx):
            old = service.find(tx.conn, tx.lid, id)
            check(cmd, links.task_proof(db, tx.conn, tx.library, old), cmd.expected_revision)
            if action == "undo":
                service.undo(tx, old, cmd.event_id)
            else:
                service.transition(tx, old, action, getattr(cmd, "reason", None))
            return links.signed(db, tx, id)

        route = request.method + " " + request.url.path.removeprefix("/api/v1")
        return respond(request, transact(db, cmd, route, execute))

    @app.put("/api/v1/tasks/{id}/completion")
    def completion(id: str, cmd: Complete, request: Request):
        return transition(request, id, cmd, "complete" if cmd.completed else "reopen")

    @app.post("/api/v1/tasks/{id}/cancel")
    def cancel(id: str, cmd: Cancel, request: Request):
        return transition(request, id, cmd, "cancel")

    @app.post("/api/v1/tasks/{id}/reopen")
    def reopen(id: str, cmd: Expected, request: Request):
        return transition(request, id, cmd, "reopen_cancelled")

    @app.post("/api/v1/tasks/{id}/undo")
    def undo(id: str, cmd: Undo, request: Request):
        return transition(request, id, cmd, "undo")

    @app.post("/api/v1/tasks/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        return transition(request, id, cmd, "delete")

    @app.post("/api/v1/tasks/{id}/restore")
    def restore(id: str, cmd: Expected, request: Request):
        return transition(request, id, cmd, "restore")

    @app.get("/api/v1/settings")
    def get_settings(request: Request):
        with db.engine.connect() as c:
            values, _ = features.read(c, db.identity(c))
        return response(request, values)

    @app.put("/api/v1/settings/{key}")
    def put_setting(key: str, cmd: Setting, request: Request):
        if key == "timezone":
            require(workspace_settings.valid(key, cmd.value), "INVALID_INPUT", "Invalid timezone", 422)
        return respond(request, transact(db, cmd, "PUT /settings/" + key, refresh))
