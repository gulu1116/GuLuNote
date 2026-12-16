"""Batch creation and reversible organization endpoints."""

from typing import Literal
from pydantic import Field
from fastapi import Request, Query
from sqlalchemy import select
from app.core.types import Command, Empty, uid, now, iso
from app.core.errors import require
from app.infrastructure.uow import transact
from .history import readable
from app.main import response, respond
from app.modules.notes import service as notes
from .schema import batches, operations
from . import service, organization


class Batch(Command):
    note_ids: list[str] = Field(min_length=1, max_length=20)
    provider_id: str
    mode: Literal["basic", "agent"] = "basic"


def register(app, snapshot):
    db = app.state.db

    @app.post("/api/v1/ai/organization/batches")
    def create(cmd: Batch, request: Request):
        from .routes import Analysis

        def action(tx):
            require(
                len(set(cmd.note_ids)) == len(cmd.note_ids), "INVALID_INPUT", "笔记不可重复", 422
            )
            bid, items = uid(), []
            for id in cmd.note_ids:
                note = notes.get(tx.conn, tx.lid, id)
                result = service.create(
                    tx,
                    Analysis(
                        operation_id=uid(),
                        library_epoch=tx.epoch,
                        note_id=id,
                        source_revision=str(note["revision"]),
                        provider_id=cmd.provider_id,
                        mode=cmd.mode,
                    ),
                    "analysis",
                )
                items.append(
                    {"note_id": id, "title": note["title"], "request_id": result["request_id"]}
                )
            tx.conn.execute(
                batches.insert().values(
                    id=bid,
                    library_id=tx.lid,
                    epoch=tx.epoch,
                    provider_id=cmd.provider_id,
                    items_json=items,
                    created_at=now(),
                )
            )
            return {"id": bid}

        return respond(
            request, transact(db, cmd, "POST /ai/organization/batches", action, status=202)
        )

    @app.get("/api/v1/ai/organization/batches")
    def history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            items = [
                dict(row)
                for row in conn.execute(
                    select(batches)
                    .where(batches.c.library_id == lib["id"], readable(batches, lib))
                    .order_by(batches.c.created_at.desc(), batches.c.id).offset(offset).limit(limit + 1)
                ).mappings()
            ]
        return response(
            request,
            {
                "items": [
                    {
                        "id": row["id"],
                        "count": len(row["items_json"]),
                        "created_at": iso(row["created_at"]),
                    }
                    for row in items[:limit]
                ],
                "next_offset": offset + limit if len(items) > limit else None
            },
        )

    @app.get("/api/v1/ai/organization/batches/{id}")
    def get(id: str, request: Request):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            batch = (
                conn.execute(
                    select(batches).where(
                        batches.c.id == id,
                        batches.c.library_id == lib["id"],
                        readable(batches, lib),
                    )
                )
                .mappings()
                .first()
            )
            require(batch, "NOT_FOUND", "整理批次不存在或知识库已恢复", 404)
            items = []
            for item in batch["items_json"]:
                result = snapshot(item["request_id"], conn)
                require(result["epoch"] == batch["epoch"] and result["kind"] == "analysis"
                        and result["provider_id"] == batch["provider_id"]
                        and result["scope_json"].get("note_ids") == [item["note_id"]],
                        "NOT_FOUND", "无法核对原批次", 404)
                result.pop("evidence", None)
                items.append({**item, "result": result})
        return response(request, {"id": id, "items": items, "created_at": iso(batch["created_at"])})

    @app.get("/api/v1/ai/organization/operations")
    def changes(request: Request, note_id: str | None = None, offset: int = Query(0, ge=0),
                limit: int = Query(100, ge=1, le=100)):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            query = select(operations).where(readable(operations, lib))
            if note_id:
                query = query.where(operations.c.note_id == note_id)
            rows = [
                dict(row)
                for row in conn.execute(
                    query.order_by(operations.c.created_at.desc(), operations.c.id).offset(offset).limit(limit + 1)
                ).mappings()
            ]
        return response(
            request,
            {
                "items": [
                    {
                        **row,
                        "created_at": iso(row["created_at"]),
                        "can_undo": row["epoch"] == lib["epoch"] and row["state"] == "applied",
                    }
                    for row in rows[:limit]
                ],
                "next_offset": offset + limit if len(rows) > limit else None
            },
        )

    @app.post("/api/v1/ai/organization/operations/{id}/undo")
    def undo(id: str, cmd: Empty, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /ai/organization/operations/" + id + "/undo",
                lambda tx: organization.undo(tx, id, cmd),
            ),
        )

    from .automation_routes import register as register_automation

    register_automation(app)

    from .action_routes import register as register_actions

    register_actions(app)

    from .session_routes import register as register_sessions

    register_sessions(app)

    from .documents import register as register_documents

    register_documents(app)

    from .discovery import register as register_discovery

    register_discovery(app)

    from .collections import register as register_collections
    register_collections(app)

    from .knowledge_routes import register as register_knowledge
    register_knowledge(app)
