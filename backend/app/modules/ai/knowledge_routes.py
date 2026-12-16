"""Explicit confirmation and management endpoints for knowledge workflows."""

from typing import Literal
from fastapi import Request, Query
from pydantic import Field
from sqlalchemy import select, delete
from app.core.types import Command, Expected, Counter
from app.core.errors import require
from app.infrastructure.uow import transact
from app.main import response, respond
from .history import readable
from .schema import knowledge_cards as cards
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
        with db.engine.connect() as conn:
            library = db.identity(conn)
            term = q.strip().casefold()
            q = select(cards).where(
                readable(cards, library),
                cards.c.kind.in_(
                    [kind]
                    if kind
                    else (
                        ["project", "study", "summary"] if include_summary else ["project", "study"]
                    )
                ),
            )
            if note_id:
                q = q.where(cards.c.note_id == note_id)
            if request_id:
                q = q.where(cards.c.request_id == request_id)
            if due:
                from types import SimpleNamespace

                today = service.local_today(
                    SimpleNamespace(conn=conn, lid=library["id"], library=library)
                ).isoformat()
                q = q.where(
                    cards.c.kind == "study",
                    cards.c.payload_json["paused"].as_boolean().is_(False),
                    cards.c.payload_json["due_date"].as_string() <= today,
                )
            rows = q.order_by(cards.c.updated_at.desc(), cards.c.id)
            if term:
                # 只检索当前可见投影；过滤完成后再计分页。
                items = []
                for row in conn.execute(rows).mappings():
                    item = service.detail(conn, library, row)
                    if any(term in text.casefold() for text in (
                        item["title"], item["body"], item["payload"].get("user_notes") or ""
                    )):
                        items.append(item)
                        if len(items) > offset + limit:
                            break
                items = items[offset:]
            else:
                items = [service.detail(conn, library, row) for row in
                         conn.execute(rows.offset(offset).limit(limit + 1)).mappings()]
        return response(
            request, {"items": items[:limit], "next_offset": offset + limit if len(items) > limit else None}
        )

    @app.get("/api/v1/ai/cards/{id}")
    def detail(id: str, request: Request):
        from types import SimpleNamespace

        with db.engine.connect() as conn:
            library = db.identity(conn)
            row = service.get(SimpleNamespace(conn=conn, lid=library["id"], library=library), id)
            return response(request, service.detail(conn, library, row))

    @app.post("/api/v1/ai/cards")
    def confirm(cmd: Confirm, request: Request):
        require(
            not cmd.card_id or cmd.kind == "project", "INVALID_INPUT", "学习卡不能合并覆盖", 422
        )
        return respond(
            request, transact(db, cmd, "POST /ai/cards", lambda tx: service.confirm(tx, cmd))
        )

    @app.put("/api/v1/ai/cards/{id}")
    def update(id: str, cmd: Update, request: Request):
        return respond(
            request,
            transact(db, cmd, f"PUT /ai/cards/{id}", lambda tx: service.update_card(tx, id, cmd)),
        )

    @app.post("/api/v1/ai/cards/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        def action(tx):
            row = service.get(tx, id)
            require(
                row["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "卡片已变化"
            )
            tx.conn.execute(delete(cards).where(cards.c.id == id))
            return {"deleted": True}

        return respond(request, transact(db, cmd, f"POST /ai/cards/{id}/delete", action))

    @app.post("/api/v1/ai/selection/apply")
    def apply(cmd: Edit, request: Request):
        from .scope import check_apply

        def action(tx):
            check_apply(db, tx, cmd.request_id, cmd)
            return selection_edit.apply(tx, cmd)

        return respond(request, transact(db, cmd, "POST /ai/selection/apply", action))

    @app.post("/api/v1/ai/selection/{id}/undo")
    def undo(id: str, cmd: Command, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                f"POST /ai/selection/{id}/undo",
                lambda tx: selection_edit.undo(tx, id, cmd),
            ),
        )

    @app.post("/api/v1/ai/cards/{id}/refresh-summary")
    def refresh_summary(id: str, cmd: RefreshSummary, request: Request):
        def action(tx):
            from . import actions, knowledge_sources
            from app.modules.notes import service as notes
            from sqlalchemy import update
            from app.core.types import now
            from app.infrastructure.schema import jobs

            row = service.get(tx, id)
            require(row["kind"] == "summary", "INVALID_INPUT", "不是已保存的资料总结", 422)
            n = notes.get(tx.conn, tx.lid, row["note_id"])
            require(
                str(n["revision"]) == cmd.expected_revision,
                "REVISION_CONFLICT",
                "这篇总结已有编辑，请重新核对",
            )
            r, evidence = actions.request_sources(tx, cmd.request_id)
            job_payload = (
                tx.conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == r["job_id"])) or {}
            )
            require(
                job_payload.get("target")
                == {"note_id": n["id"], "revision": cmd.expected_revision},
                "REVISION_CONFLICT",
                "总结在生成期间已变化，请重新核对",
            )
            allowed = {s["note_id"] for s in row["sources_json"] if s.get("note_id")}
            require(
                evidence and all(e["note_id"] in allowed for e in evidence),
                "INVALID_INPUT",
                "更新资料超出原来源，请另存新笔记",
                422,
            )
            body = "> AI 整理内容，请结合原始资料核对。\n\n" + r["result_json"]["answer"]
            body += "\n\n## 原始资料\n\n" + "\n".join(
                f"- [来源 {i+1}](note:{e['note_id']})" for i, e in enumerate(evidence)
            )
            result = selection_edit.save_text(tx, n, body, cmd.operation_id)
            payload = dict(row["payload_json"])
            payload.pop("source_deleted", None)
            tx.conn.execute(
                update(cards)
                .where(cards.c.id == id)
                .values(
                    request_id=r["id"],
                    epoch=tx.epoch,
                    sources_json=knowledge_sources.snapshot(tx, evidence),
                    scope_json=r["scope_json"],
                    payload_json=payload,
                    revision=row["revision"] + 1,
                    updated_at=now(),
                )
            )
            return result

        return respond(request, transact(db, cmd, f"POST /ai/cards/{id}/refresh-summary", action))
