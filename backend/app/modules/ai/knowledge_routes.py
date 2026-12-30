"""Explicit confirmation and management endpoints for knowledge workflows."""

from typing import Literal
from fastapi import Request, Query
from pydantic import Field
from app.core.types import Command, Expected, Counter
from app.core.errors import require
from app.infrastructure.uow import ReadContext
from app.http import response, write_command
from . import knowledge_cards as service, selection_edit


class Confirm(Command):
    request_id: str
    kind: Literal["project", "study"]
    title: str = Field(default="项目接续卡", max_length=512)
    card_id: str | None = None
    expected_revision: Counter = "0"
    scope_ref: dict = {}


class Update(Expected):
    user_notes: str | None = Field(default=None, max_length=10000)
    paused: bool | None = None
    question: str | None = Field(default=None, max_length=512)
    answer: str | None = Field(default=None, max_length=12000)
    review: Literal["remembered", "again"] | None = None


class Edit(Expected):
    request_id: str
    action: Literal["replace", "append"]
    replacement: str | None = Field(default=None, min_length=1, max_length=24000)


class RefreshSummary(Expected):
    request_id: str


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/cards")
    def listing(
        request: Request,
        kind: Literal["project", "study", "summary"] | None = None,
        note_id: str | None = None,
        q: str = "",
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
        due: bool = False,
        request_id: str | None = None,
        include_summary: bool = False,
    ):
        with db.read_library(snapshot=True) as (conn, lib):
            result = service.page(
                ReadContext(conn, lib), q, offset, limit, kind=kind, include_summary=include_summary,
                note_id=note_id, request_id=request_id, due=due,
            )
        return response(request, result)

    @app.get("/api/v1/ai/cards/{id}")
    def detail(id: str, request: Request):
        with db.read_library(snapshot=True) as (conn, lib):
            tx = ReadContext(conn, lib)
            return response(request, service.details(tx, [service.get(tx, id)])[0])

    @app.post("/api/v1/ai/cards")
    def confirm(cmd: Confirm, request: Request):
        require(
            not cmd.card_id or cmd.kind == "project", "INVALID_INPUT", "学习卡不能合并覆盖", 422
        )
        return write_command(request, cmd, lambda tx: service.confirm(tx, cmd))

    @app.put("/api/v1/ai/cards/{id}")
    def update(id: str, cmd: Update, request: Request):
        return write_command(request, cmd, lambda tx: service.update_card(tx, id, cmd))

    @app.post("/api/v1/ai/cards/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        return write_command(request, cmd, lambda tx: service.remove(tx, id, cmd))

    @app.post("/api/v1/ai/selection/apply")
    def apply(cmd: Edit, request: Request):
        return write_command(request, cmd, lambda tx: selection_edit.apply(tx, cmd))

    @app.post("/api/v1/ai/selection/{id}/undo")
    def undo(id: str, cmd: Command, request: Request):
        return write_command(request, cmd, lambda tx: selection_edit.undo(tx, id, cmd))

    @app.post("/api/v1/ai/cards/{id}/refresh-summary")
    def refresh_summary(id: str, cmd: RefreshSummary, request: Request):
        return write_command(request, cmd, lambda tx: service.refresh_summary(tx, id, cmd))
