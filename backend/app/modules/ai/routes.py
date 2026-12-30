"""AI requests and registration of the model, review and knowledge endpoints."""

import json
import time
from fastapi import Request, Query
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy import select, update
from app.core.types import Command, Empty
from app.core.errors import require
from app.http import response, write_command
from app.infrastructure.schema import jobs
from . import ACTIVE_REQUESTS, organization, organization_routes, scope
from .commands import Analysis, ApplySelection, Question
from .history import analysis_state, event_pending, readable, snapshots, successful_analysis
from .schema import requests
from .submission import persist


class Apply(ApplySelection, Command):
    pass


class ApplyGroup(Command):
    items: dict[str, Apply] = Field(min_length=1)


def register(app):
    from . import (
        action_routes, auth_routes, automation_routes, classification_routes, collection_routes,
        connections, discovery, documents, knowledge_routes, material_routes, provider_routes,
        session_routes,
    )

    for routes in (material_routes, auth_routes, connections, classification_routes, provider_routes):
        routes.register(app)
    db = app.state.db

    @app.post("/api/v1/ai/scope-preview")
    def preview(cmd: Question | Analysis | organization_routes.Batch, request: Request):
        from app.infrastructure.uow import locked_library

        with locked_library(db) as tx:
            tx.source = "api"
            return response(request, scope.review(db, tx, cmd, preview=True))

    def submit(request, cmd):
        def action(tx):
            plans, state = scope.review(db, tx, cmd)
            return persist(tx, cmd, plans, state)

        return write_command(request, cmd, action, status=202)

    @app.post("/api/v1/ai/questions")
    def question(cmd: Question, request: Request):
        return submit(request, cmd)

    @app.post("/api/v1/ai/analyses")
    def analysis(cmd: Analysis, request: Request):
        return submit(request, cmd)

    @app.get("/api/v1/ai/history")
    def history(
        request: Request,
        session_id: str | None = None,
        before_id: str | None = None,
        limit: int = Query(50, ge=1, le=100),
    ):
        with db.read_library(snapshot=True) as (conn, lib):
            filters = [
                readable(requests, lib),
                requests.c.kind == "question",
            ]
            if session_id:
                filters.append(requests.c.session_id == session_id)
            if before_id:
                before = conn.scalar(
                    select(requests.c.created_at).where(*filters, requests.c.id == before_id)
                )
                require(before, "NOT_FOUND", "历史记录已变化，请刷新对话", 404)
                filters.append(
                    (requests.c.created_at < before)
                    | ((requests.c.created_at == before) & (requests.c.id < before_id))
                )
            ids = list(
                conn.execute(
                    select(requests.c.id)
                    .where(*filters)
                    .order_by(requests.c.created_at.desc(), requests.c.id.desc())
                    .limit(limit + 1)
                ).scalars()
            )
            items = list(snapshots(conn, lib, reversed(ids[:limit])))
        return response(
            request,
            {
                "items": items,
                "next_before": ids[limit - 1] if len(ids) > limit else None,
            },
        )

    @app.get("/api/v1/notes/{note_id}/ai-state")
    def note_ai_state(note_id: str, request: Request):
        with db.read_library(snapshot=True) as (conn, lib):
            data = analysis_state(conn, lib, note_id)
        return response(request, data)

    @app.get("/api/v1/notes/{note_id}/analysis")
    def latest_analysis(note_id: str, request: Request):
        with db.read_library(snapshot=True) as (conn, lib):
            data = successful_analysis(conn, lib, note_id)
        return response(request, data)

    @app.get("/api/v1/ai/requests/{id}")
    @app.get("/api/v1/ai/analyses/{id}")
    def get(id: str, request: Request):
        with db.read_library(snapshot=True) as (conn, lib):
            data = next(snapshots(conn, lib, [id]))
        return response(request, data)

    @app.get("/api/v1/ai/requests/{id}/events")
    def stream(id: str, request: Request):
        # 发送响应头前检查可见性，后续每次轮询都重新校验。
        with db.read_library(snapshot=True) as (conn, lib):
            event_pending(conn, lib, id)
        try:
            last = int(request.headers.get("last-event-id", "0"))
        except ValueError:
            last = 0

        def generate():
            for _ in range(120):
                with db.read_library(snapshot=True) as (conn, library):
                    data = None
                    if not event_pending(conn, library, id):
                        if last >= 1:
                            return
                        data = next(snapshots(conn, library, [id]))
                if data is not None:
                    yield "id: 1\nevent: completed\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
                    return
                yield ": heartbeat\n\n"
                time.sleep(1)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/ai/requests/{id}/cancel")
    def cancel(id: str, cmd: Empty, request: Request):
        def action(tx):
            r = tx.conn.execute(select(requests.c.state, requests.c.job_id).where(
                requests.c.id == id, requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch
            )).mappings().first()
            require(r, "NOT_FOUND", "请求不存在", 404)
            if r["state"] in ACTIVE_REQUESTS:
                tx.conn.execute(
                    update(requests).where(requests.c.id == id).values(state="cancelled")
                )
                tx.conn.execute(
                    update(jobs)
                    .where(jobs.c.id == r["job_id"])
                    .values(state="cancelled", cancel_requested=True)
                )
            return {"id": id}

        return write_command(request, cmd, action)

    @app.post("/api/v1/ai/analyses/{id}/apply")
    def apply(id: str, cmd: Apply, request: Request):
        return write_command(request, cmd, lambda tx: organization.apply_analysis(tx, id, cmd))

    @app.post("/api/v1/ai/organization/apply")
    def apply_selected(cmd: ApplyGroup, request: Request):
        return write_command(request, cmd, lambda tx: organization.apply_group(tx, cmd.items))

    organization_routes.register(app, submit)
    for routes in (
        automation_routes, action_routes, session_routes, documents, discovery,
        collection_routes, knowledge_routes,
    ):
        routes.register(app)
