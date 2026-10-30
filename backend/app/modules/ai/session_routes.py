"""Named conversations retain their original scope and provider identity."""

from pydantic import Field
from fastapi import Request
from sqlalchemy import select, update
from app.core.types import Command, now, iso
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import transact
from .schema import requests, sessions
from app.infrastructure.schema import jobs


class Rename(Command):
    title: str = Field(min_length=1, max_length=128)


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/sessions")
    def listing(request: Request, q: str = ""):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            rows = list(
                conn.execute(
                    select(requests, jobs.c.payload_json)
                    .join(jobs, jobs.c.id == requests.c.job_id)
                    .where(
                        requests.c.library_id == lib["id"],
                        requests.c.epoch == lib["epoch"],
                        requests.c.kind == "question",
                    )
                    .order_by(requests.c.created_at.desc(), requests.c.id.desc())
                    .limit(1000)
                ).mappings()
            )
            names = {
                r["id"]: r["title"]
                for r in conn.execute(
                    select(sessions).where(
                        sessions.c.library_id == lib["id"], sessions.c.epoch == lib["epoch"]
                    )
                ).mappings()
            }
        found = {}
        for r in rows:
            if r["payload_json"].get("workflow", "general") not in {"general", "compare", "decisions", "weekly"}:
                continue
            sid = r["session_id"]
            if sid not in found:
                found[sid] = {
                    "id": sid,
                    "title": names.get(sid, r["question"][:128]),
                    "scope": r["scope_json"],
                    "workflow": r["payload_json"].get("workflow", "general"),
                    "mode": "agent" if r["payload_json"].get("provider_snapshot", {}).get("agent_mode") else "basic",
                    "provider_id": r["provider_id"],
                    "provider_revision": str(r["provider_revision"]),
                    "updated_at": iso(r["created_at"]),
                    "count": 0,
                }
            found[sid]["count"] += 1
        items = [r for r in found.values() if q.casefold() in r["title"].casefold()][:50]
        return response(request, {"items": items, "history_limit": 1000})

    @app.put("/api/v1/ai/sessions/{id}/title")
    def rename(id: str, cmd: Rename, request: Request):
        def action(tx):
            require(bool(cmd.title.strip()), "INVALID_INPUT", "对话名称不能为空", 422)
            require(
                tx.conn.scalar(
                    select(requests.c.id)
                    .where(
                        requests.c.library_id == tx.lid,
                        requests.c.epoch == tx.epoch,
                        requests.c.session_id == id,
                    )
                    .limit(1)
                ),
                "NOT_FOUND",
                "对话不存在",
                404,
            )
            row = (
                tx.conn.execute(
                    select(sessions).where(sessions.c.id == id, sessions.c.library_id == tx.lid)
                )
                .mappings()
                .first()
            )
            values = {"title": cmd.title.strip(), "updated_at": now()}
            if row:
                tx.conn.execute(update(sessions).where(sessions.c.id == id).values(**values))
            else:
                tx.conn.execute(
                    sessions.insert().values(id=id, library_id=tx.lid, epoch=tx.epoch, **values)
                )
            return {"id": id, "title": values["title"]}

        return respond(request, transact(db, cmd, "PUT /ai/sessions/" + id + "/title", action))
