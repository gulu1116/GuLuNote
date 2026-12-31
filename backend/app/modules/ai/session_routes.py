"""Named conversations retain their original scope and provider identity."""

from pydantic import Field
from fastapi import Request, Query
from sqlalchemy import update
from app.core.types import Command, now
from app.core.errors import require
from app.http import read_response, write_command
from .history import readable_requests, session_page
from .request_jobs import SESSION_JOIN
from .schema import requests, sessions


class Rename(Command):
    title: str = Field(min_length=1, max_length=128)


def register(app):
    @app.get("/api/v1/ai/sessions")
    def listing(
        request: Request,
        q: str = "",
        workflow: str = "",
        provider_id: str = "",
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
    ):
        return read_response(request, lambda conn, lib: session_page(
            conn, lib, q.strip(), workflow, provider_id, offset, limit,
        ))

    @app.put("/api/v1/ai/sessions/{id}/title")
    def rename(id: str, cmd: Rename, request: Request):
        def action(tx):
            title = cmd.title.strip()
            require(bool(title), "INVALID_INPUT", "对话名称不能为空", 422)
            row = tx.conn.execute(
                readable_requests(tx.library, sessions.c.id)
                .outerjoin(sessions, SESSION_JOIN)
                .where(requests.c.kind == "question", requests.c.session_id == id)
                .limit(1)
            ).first()
            require(row is not None, "NOT_FOUND", "对话不存在", 404)
            values = {"title": title, "updated_at": now()}
            if row.id is not None:
                tx.conn.execute(update(sessions).where(sessions.c.id == id).values(**values))
            else:
                tx.conn.execute(
                    sessions.insert().values(id=id, library_id=tx.lid, epoch=tx.epoch, **values)
                )
            return {"id": id, "title": title}

        return write_command(request, cmd, action)
