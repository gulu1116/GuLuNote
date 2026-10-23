import json
import os
import time
from typing import Literal
from fastapi import Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy import select, update
from app.core.types import Command, Expected, Empty, Counter, uid
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import transact
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from app.modules.notes.routes import Move, Tags
from .schema import providers, requests, citations, analyses
from . import service
from .provider import validate_endpoint


class Provider(Command):
    display_name: str = Field(max_length=128)
    kind: Literal["mock", "openai_compatible_chat_completions", "codex"]
    endpoint: str = ""
    model: str = ""
    parameters: dict = {}


class Credential(Expected):
    action: Literal["set", "clear"]
    secret: str = ""


class Question(Command):
    question: str = Field(min_length=1, max_length=20000)
    scope: dict = Field(default_factory=lambda: {"kind": "all"})
    provider_id: str
    session_id: str | None = None


class Analysis(Command):
    note_id: str
    source_revision: Counter
    provider_id: str
    requested_outputs: list[str] = ["summary", "keywords", "tags", "folder"]


class Apply(Command):
    source_revision: Counter
    tree_revision: Counter
    content_hash: str
    folder_id: str | None = None
    tag_ids: list[str] = []


def register(app):
    db = app.state.db
    app.state.ai_ready = True

    @app.get("/api/v1/providers")
    def listing(request: Request):
        with db.engine.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    select(providers).where(providers.c.library_id == db.identity(c)["id"])
                ).mappings()
            ]
            for r in rows:
                r["revision"] = str(r["revision"])
                r["key_configured"] = bool(r.pop("secret_ref"))
                r["verified"] = False
        return response(request, {"items": rows})

    @app.post("/api/v1/providers")
    def create(cmd: Provider, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)
        if cmd.kind == "openai_compatible_chat_completions":
            validate_endpoint(cmd.endpoint, db.config.mode)
        require(
            set(cmd.parameters) <= {"temperature", "max_tokens", "scenario"},
            "INVALID_INPUT",
            "模型参数未登记",
            422,
        )

        def action(tx):
            id = uid()
            tx.conn.execute(
                providers.insert().values(
                    id=id,
                    library_id=tx.lid,
                    display_name=cmd.display_name,
                    kind=cmd.kind,
                    endpoint=cmd.endpoint,
                    model=cmd.model,
                    parameters_json=cmd.parameters,
                    revision=1,
                )
            )
            return {"id": id, "revision": "1"}

        return respond(request, transact(db, cmd, "POST /providers", action))

    @app.post("/api/v1/providers/{id}/credentials")
    def credentials(id: str, cmd: Credential, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机配置密钥", 403)

        def action(tx):
            p = service.provider(tx, id)
            require(
                p["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "模型配置已变化"
            )
            ref = uid() if cmd.action == "set" else None
            if ref:
                require(bool(cmd.secret), "INVALID_INPUT", "密钥不能为空", 422)
                fd = os.open(
                    db.config.root / "secrets" / ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(fd, "w") as f:
                    f.write(cmd.secret)
                    f.flush()
                    os.fsync(f.fileno())
            tx.conn.execute(
                update(providers)
                .where(providers.c.id == id)
                .values(secret_ref=ref, revision=p["revision"] + 1)
            )
            return {"key_configured": bool(ref), "revision": str(p["revision"] + 1)}

        # Do not persist a plaintext credential in the operation payload hash or receipt.
        return respond(request, transact(db, cmd, "POST /providers/" + id + "/credentials", action))

    @app.post("/api/v1/ai/questions")
    def question(cmd: Question, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /ai/questions",
                lambda tx: service.create(tx, cmd, "question"),
                status=202,
            ),
        )

    @app.post("/api/v1/ai/analyses")
    def analysis(cmd: Analysis, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /ai/analyses",
                lambda tx: service.create(tx, cmd, "analysis"),
                status=202,
            ),
        )

    def snapshot(id):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            r = (
                c.execute(select(requests).where(requests.c.id == id, requests.c.library_id == lid))
                .mappings()
                .first()
            )
            require(r, "NOT_FOUND", "请求不存在", 404)
            data = {k: r[k] for k in ["id", "session_id", "state", "result_json", "kind", "job_id"]}
            job = (
                c.execute(select(jobs.c.state, jobs.c.last_error).where(jobs.c.id == r["job_id"]))
                .mappings()
                .first()
            )
            if (
                r["state"] in {"queued", "generating"}
                and job
                and job["state"] in {"failed", "needs_confirmation"}
            ):
                data["state"] = job["state"]
                data["error"] = job["last_error"]
            ev = [
                dict(e)
                for e in c.execute(select(citations).where(citations.c.request_id == id)).mappings()
            ]
            for e in ev:
                e["source_revision"] = str(e["source_revision"])
            data["evidence"] = ev
            a = c.execute(select(analyses).where(analyses.c.id == id)).mappings().first()
            if a:
                data["analysis"] = {
                    **dict(a),
                    "source_revision": str(a["source_revision"]),
                    "tree_revision": str(a["tree_revision"]),
                }
        return data

    @app.get("/api/v1/ai/requests/{id}")
    @app.get("/api/v1/ai/analyses/{id}")
    def get(id: str, request: Request):
        return response(request, snapshot(id))

    @app.get("/api/v1/ai/requests/{id}/events")
    def stream(id: str, request: Request):
        snapshot(id)
        try:
            last = int(request.headers.get("last-event-id", "0"))
        except ValueError:
            last = 0

        def generate():
            for _ in range(120):
                data = snapshot(id)
                if data["state"] not in {"queued", "generating"}:
                    if last < 1:
                        yield (
                            "id: 1\nevent: completed\ndata: "
                            + json.dumps(data, ensure_ascii=False)
                            + "\n\n"
                        )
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
            r = (
                tx.conn.execute(
                    select(requests).where(requests.c.id == id, requests.c.library_id == tx.lid)
                )
                .mappings()
                .first()
            )
            require(r, "NOT_FOUND", "请求不存在", 404)
            if r["state"] in {"queued", "generating"}:
                tx.conn.execute(
                    update(requests).where(requests.c.id == id).values(state="cancelled")
                )
                tx.conn.execute(
                    update(jobs)
                    .where(jobs.c.id == r["job_id"])
                    .values(state="cancelled", cancel_requested=True)
                )
            return {"id": id}

        return respond(request, transact(db, cmd, "POST /ai/requests/" + id + "/cancel", action))

    @app.post("/api/v1/ai/analyses/{id}/apply")
    def apply(id: str, cmd: Apply, request: Request):
        def action(tx):
            a = tx.conn.execute(select(analyses).where(analyses.c.id == id)).mappings().first()
            require(a and a["state"] == "completed", "STALE_ANALYSIS", "分析不可应用")
            n = notes.get(tx.conn, tx.lid, a["note_id"])
            require(
                n["revision"] == int(cmd.source_revision) == a["source_revision"]
                and n["content_hash"] == cmd.content_hash == a["content_hash"]
                and tx.head["tree_revision"] == int(cmd.tree_revision) == a["tree_revision"],
                "STALE_ANALYSIS",
                "笔记或目录已变化，请重新分析",
            )
            rev = n["revision"]
            if cmd.folder_id:
                r = notes.metadata(
                    tx,
                    n["id"],
                    Move(
                        operation_id=cmd.operation_id,
                        library_epoch=tx.epoch,
                        expected_revision=str(rev),
                        target_folder_id=cmd.folder_id,
                    ),
                    "move",
                )
                rev = int(r["revision"])
            if cmd.tag_ids:
                from app.modules.catalog.schema import note_tags

                existing = list(
                    tx.conn.execute(
                        select(note_tags.c.tag_id).where(note_tags.c.note_id == n["id"])
                    ).scalars()
                )
                notes.metadata(
                    tx,
                    n["id"],
                    Tags(
                        operation_id=cmd.operation_id,
                        library_epoch=tx.epoch,
                        expected_revision=str(rev),
                        tag_ids=existing + cmd.tag_ids,
                    ),
                    "tags",
                )
            tx.conn.execute(update(analyses).where(analyses.c.id == id).values(state="applied"))
            return {"applied": True}

        return respond(request, transact(db, cmd, "POST /ai/analyses/" + id + "/apply", action))
