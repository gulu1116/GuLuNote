"""Named conversations retain their original scope and provider identity."""

from pydantic import Field
from fastapi import Request, Query
from sqlalchemy import select, update, func
from app.core.types import Command, now, iso
from app.core.errors import require
from app.http import response, write_command
from .history import job_summary, readable, readable_requests
from .schema import requests, sessions
from app.infrastructure.schema import jobs


class Rename(Command):
    title: str = Field(min_length=1, max_length=128)


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/sessions")
    def listing(
        request: Request,
        q: str = "",
        workflow: str = "",
        provider_id: str = "",
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
    ):
        with db.read_library() as (conn, lib):
            # Rank IDs before loading the last turn of each conversation. A long conversation
            # must not hide older ones or copy every answer and frozen review into the sort.
            purpose = func.coalesce(jobs.c.payload_json["workflow"].as_string(), "general")
            order = requests.c.created_at.desc(), requests.c.id.desc()
            # Share one sort. Counting a full frame keeps the total even on the first row.
            window = dict(partition_by=requests.c.session_id, order_by=order)
            ranked = (
                readable_requests(
                    lib, requests.c.id, requests.c.created_at,
                    func.row_number().over(**window).label("position"),
                    func.count().over(**window, rows=(None, None)).label("turn_count"),
                )
                .where(
                    requests.c.kind == "question",
                    purpose.in_(["general", "compare", "decisions", "weekly"]),
                    *([purpose == workflow] if workflow else []),
                    *([requests.c.provider_id == provider_id] if provider_id else []),
                )
                .subquery()
            )
            title = func.coalesce(sessions.c.title, requests.c.question)
            owner = (sessions.c.id == requests.c.session_id) & readable(sessions, lib)
            page = select(ranked.c.id, ranked.c.turn_count).where(ranked.c.position == 1)
            if term := q.strip():
                page = (page.join(requests, requests.c.id == ranked.c.id)
                        .outerjoin(sessions, owner).where(title.contains(term, autoescape=True)))
            page = (page.order_by(ranked.c.created_at.desc(), ranked.c.id.desc())
                    .offset(offset).limit(limit + 1).subquery())
            query = (
                select(
                    requests.c.session_id, requests.c.epoch, requests.c.created_at,
                    requests.c.provider_id, requests.c.provider_revision, requests.c.scope_json,
                    page.c.turn_count, func.left(title, 128).label("session_title"), job_summary,
                )
                .select_from(page)
                .join(requests, requests.c.id == page.c.id)
                .join(jobs, jobs.c.id == requests.c.job_id)
                .outerjoin(sessions, owner)
                .order_by(*order)
            )
            rows = conn.execute(query).mappings().all()
        items = []
        for r in rows[:limit]:
            snapshot = r["payload_json"].get("provider_snapshot", {})
            items.append(
                {
                    "id": r["session_id"],
                    "title": r["session_title"],
                    "scope": r["scope_json"],
                    "context_summary": r["payload_json"].get("context_summary"),
                    "origin_epoch": r["epoch"],
                    "workflow": r["payload_json"].get("workflow", "general"),
                    "mode": "agent" if snapshot.get("agent_mode") else "basic",
                    "provider_id": r["provider_id"],
                    "provider_revision": str(r["provider_revision"]),
                    "provider_name": snapshot.get("display_name", "之前的服务"),
                    "model": snapshot.get("model", ""),
                    "updated_at": iso(r["created_at"]),
                    "count": r["turn_count"],
                }
            )
        return response(
            request, {"items": items, "next_offset": offset + limit if len(rows) > limit else None}
        )

    @app.put("/api/v1/ai/sessions/{id}/title")
    def rename(id: str, cmd: Rename, request: Request):
        def action(tx):
            require(bool(cmd.title.strip()), "INVALID_INPUT", "对话名称不能为空", 422)
            require(
                tx.conn.scalar(
                    select(requests.c.id)
                    .where(
                        readable(requests, tx.library),
                        requests.c.kind == "question",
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
                    select(sessions).where(sessions.c.id == id, readable(sessions, tx.library))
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

        return write_command(request, cmd, action)
