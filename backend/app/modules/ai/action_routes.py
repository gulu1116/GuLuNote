from datetime import date
from typing import Literal
from pydantic import Field
from fastapi import Request
from sqlalchemy import select
from app.core.types import Command, iso
from app.core.errors import require
from app.infrastructure.uow import transact
from app.main import response, respond
from .schema import artifacts, requests, citations
from .history import readable
from . import actions


class CreateAction(Command):
    kind: Literal["task", "note"]
    item_index: int = Field(default=0, ge=0, le=19)
    title: str = Field(default="", max_length=512)
    body: str | None = Field(default=None, max_length=100000)
    folder_id: str | None = None
    plan_date: date | None = None
    due_date: date | None = None


def register(app):
    db = app.state.db

    @app.post("/api/v1/ai/requests/{id}/actions")
    def create(id: str, cmd: CreateAction, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /ai/requests/" + id + "/actions",
                lambda tx: actions.create(tx, id, cmd),
            ),
        )

    @app.get("/api/v1/ai/requests/{id}/actions")
    def listing(id: str, request: Request):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            require(
                conn.scalar(
                    select(requests.c.id).where(
                        requests.c.id == id, readable(requests, lib)
                    )
                ),
                "NOT_FOUND",
                "结果不存在",
                404,
            )
            result = conn.scalar(select(requests.c.result_json).where(requests.c.id == id)) or {}
            evidence = list(
                conn.execute(select(citations).where(citations.c.request_id == id)).mappings()
            )
            task_keys = {
                actions.action_key("task", i, result, evidence): i
                for i in range(len(result.get("action_items", [])))
            }
            rows = [
                dict(r)
                for r in conn.execute(
                    select(artifacts).where(
                        (artifacts.c.request_id == id)
                        | artifacts.c.action_key.in_(list(task_keys)),
                        artifacts.c.library_id == lib["id"],
                        readable(artifacts, lib),
                    )
                ).mappings()
            ]
        for row in rows:
            row["created_at"] = iso(row["created_at"])
            row["item_index"] = task_keys.get(row["action_key"], 0)
        return response(request, {"items": rows})
