from fastapi import Request
from app.core.types import Command
from app.http import response, write_command
from .commands import ActionInput
from . import actions


class CreateAction(ActionInput, Command):
    pass


def register(app):
    db = app.state.db

    @app.post("/api/v1/ai/requests/{id}/actions")
    def create(id: str, cmd: CreateAction, request: Request):
        return write_command(request, cmd, lambda tx: actions.create(tx, id, cmd))

    @app.get("/api/v1/ai/requests/{id}/actions")
    def listing(id: str, request: Request):
        with db.engine.connect() as conn:
            rows = actions.listing(conn, db.identity(conn), id)
        return response(request, {"items": rows})
