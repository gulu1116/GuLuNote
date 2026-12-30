"""Batch creation and reversible organization endpoints."""

from fastapi import Request, Query
from app.core.types import Empty
from app.http import response, write_command
from .commands import BatchSelection, Confirmed
from .history import batch_detail, batch_history, operation_history
from . import organization


# Preserve the qualified OpenAPI schema name alongside workspace_settings.Batch.
class Batch(BatchSelection, Confirmed):
    pass


def register(app, submit):
    db = app.state.db

    @app.post("/api/v1/ai/organization/batches")
    def create(cmd: Batch, request: Request):
        return submit(request, cmd)

    @app.get("/api/v1/ai/organization/batches")
    def history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        with db.read_library() as (conn, lib):
            page = batch_history(conn, lib, offset, limit)
        return response(request, page)

    @app.get("/api/v1/ai/organization/batches/{id}")
    def get(id: str, request: Request):
        with db.read_library(snapshot=True) as (conn, lib):
            data = batch_detail(conn, lib, id)
        return response(request, data)

    @app.get("/api/v1/ai/organization/operations")
    def changes(request: Request, note_id: str | None = None, offset: int = Query(0, ge=0),
                limit: int = Query(100, ge=1, le=100)):
        with db.read_library() as (conn, lib):
            page = operation_history(conn, lib, note_id, offset, limit)
        return response(request, page)

    @app.post("/api/v1/ai/organization/operations/{id}/undo")
    def undo(id: str, cmd: Empty, request: Request):
        return write_command(request, cmd, lambda tx: organization.undo(tx, id))
