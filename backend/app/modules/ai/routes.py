import json
import os
import time
from typing import Literal
from fastapi import Request, Query
from fastapi.responses import StreamingResponse
from pydantic import Field
from app.modules import features
from sqlalchemy import select, update, delete
from app.core.types import Command, Expected, Empty, Counter, uid, iso
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import transact
from .history import readable
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from .schema import providers, requests, citations, analyses
from . import service, scope
from .organization_routes import Batch
from .provider import validate_endpoint, normalize_endpoint


class Provider(Command):
    display_name: str = Field(max_length=128)
    kind: Literal["mock", "openai_compatible_chat_completions", "codex"]
    endpoint: str = Field(default="", max_length=1024)
    model: str = Field(default="", max_length=255)
    parameters: dict = {}


class Credential(Expected):
    action: Literal["set", "clear"]
    secret: str = ""


class EditProvider(Provider):
    expected_revision: Counter


def validate_provider(cmd, mode):
    cmd.display_name = cmd.display_name.strip()
    cmd.model = cmd.model.strip()
    require(bool(cmd.display_name), "INVALID_INPUT", "请输入服务名称", 422)
    if cmd.kind == "openai_compatible_chat_completions":
        cmd.endpoint = normalize_endpoint(cmd.endpoint)
        validate_endpoint(cmd.endpoint, mode)
    if cmd.kind == "codex":
        require(not cmd.endpoint, "INVALID_INPUT", "Codex 官方账号不使用自定义 API 地址", 422)
    allowed = {"scenario"} if cmd.kind == "mock" else {"temperature", "max_tokens", "agent_mode"}
    if cmd.kind == "codex":
        allowed = {"agent_mode"}
    require(set(cmd.parameters) <= allowed, "INVALID_INPUT", "模型参数未登记", 422)
    for key, value in cmd.parameters.items():
        valid = {
            "agent_mode": isinstance(value, bool),
            "temperature": type(value) in {int, float} and 0 <= value <= 2,
            "max_tokens": type(value) is int and 1 <= value <= 32768,
            "scenario": isinstance(value, str),
        }[key]
        require(valid, "INVALID_INPUT", "模型参数格式或范围不正确", 422)


class ProviderTest(Expected):
    agent_test: bool = False


class Question(scope.Confirmed):
    mode: Literal["basic", "agent"] | None = None
    question: str = Field(min_length=1, max_length=20000)
    scope: dict = Field(default_factory=lambda: {"kind": "all"})
    provider_id: str
    session_id: str | None = None
    selection: dict | None = None
    target_note_id: str | None = None
    target_revision: Counter | None = None
    workflow: Literal["general", "compare", "decisions", "weekly", "project", "study", "rewrite", "collection"] = "general"


class Analysis(scope.Confirmed):
    mode: Literal["basic", "agent"] = "basic"
    note_id: str
    source_revision: Counter
    provider_id: str
    requested_outputs: list[str] = ["summary", "keywords", "tags", "folder"]


class Apply(Command):
    manual_selection: bool = False
    target_path: list[str] | None = None
    source_revision: Counter
    tree_revision: Counter
    content_hash: str
    folder_id: str | None = None
    tag_ids: list[str] = []
    tag_names: list[str] = Field(default_factory=list, max_length=30)
    new_folder_proposal: dict | None = None


class ApplyGroup(Command):
    items: dict[str, Apply] = Field(min_length=1)


def register(app):
    from . import auth_routes, connections, classification, materials

    materials.register(app)
    auth_routes.register(app)
    connections.register(app)
    classification.register(app)
    db = app.state.db
    app.state.ai_ready = True

    @app.get("/api/v1/providers")
    def listing(request: Request):
        with db.engine.connect() as c:
            library = db.identity(c)
            rows = [
                dict(r)
                for r in c.execute(
                    select(providers).where(providers.c.library_id == library["id"])
                ).mappings()
            ]
            for r in rows:
                tests = list(
                    c.execute(
                        select(jobs.c.state, jobs.c.payload_json)
                        .where(
                            jobs.c.library_id == r["library_id"],
                            jobs.c.epoch == library["epoch"],
                            jobs.c.type == "provider_test",
                            jobs.c.payload_json["provider_id"].as_string() == r["id"],
                            jobs.c.payload_json["revision"].as_integer() == r["revision"],
                        )
                        .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
                        .limit(50)
                    ).mappings()
                )
                basic = next(
                    (t["state"] for t in tests if not t["payload_json"].get("agent_test")), None
                )
                agent_state = next(
                    (t["state"] for t in tests if t["payload_json"].get("agent_test")), None
                )
                r["revision"] = str(r["revision"])
                r["key_configured"] = bool(r.pop("secret_ref"))
                r["verified"] = basic == "succeeded"
                r["last_test_status"] = basic
                r["agent_verified"] = agent_state == "succeeded"
                r["agent_test_status"] = agent_state
        return response(request, {"items": rows})

    @app.post("/api/v1/providers")
    def create(cmd: Provider, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)
        validate_provider(cmd, db.config.mode)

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
                p["kind"] == "openai_compatible_chat_completions",
                "INVALID_INPUT",
                "此配置不使用 API 密钥",
                422,
            )
            require(
                p["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "模型配置已变化"
            )
            ref = uid() if cmd.action == "set" else None
            if ref:
                secret = cmd.secret.strip()
                require(
                    bool(secret) and secret.isascii() and secret.isprintable() and " " not in secret,
                    "INVALID_INPUT",
                    "请仅粘贴 API Key，不要包含空格、前缀或换行。",
                    422,
                )
                fd = os.open(
                    db.config.root / "secrets" / ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(secret)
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

    @app.put("/api/v1/providers/{id}")
    def edit_provider(id: str, cmd: EditProvider, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)
        validate_provider(cmd, db.config.mode)

        def action(tx):
            p = service.provider(tx, id)
            require(p["kind"] == cmd.kind, "INVALID_INPUT", "切换接入方式请新建配置", 422)
            require(
                p["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "模型配置已变化"
            )
            tx.conn.execute(
                update(providers)
                .where(providers.c.id == id)
                .values(
                    display_name=cmd.display_name,
                    kind=cmd.kind,
                    endpoint=cmd.endpoint,
                    model=cmd.model,
                    parameters_json=cmd.parameters,
                    secret_ref=p["secret_ref"]
                    if p["endpoint"] == cmd.endpoint and p["kind"] == cmd.kind
                    else None,
                    revision=p["revision"] + 1,
                )
            )
            return {"id": id, "revision": str(p["revision"] + 1)}

        return respond(request, transact(db, cmd, "PUT /providers/" + id, action))

    @app.post("/api/v1/providers/{id}/delete")
    def delete_provider(id: str, cmd: Expected, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)

        def action(tx):
            p = service.provider(tx, id)
            require(
                p["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "模型配置已变化"
            )
            active = list(
                tx.conn.execute(
                    select(requests.c.job_id).where(
                        requests.c.provider_id == id, requests.c.state.in_(["queued", "generating"])
                    )
                ).scalars()
            )
            tx.conn.execute(
                update(requests).where(requests.c.job_id.in_(active)).values(state="cancelled")
            )
            tx.conn.execute(
                update(jobs)
                .where(jobs.c.id.in_(active))
                .values(state="cancelled", cancel_requested=True)
            )
            if p["kind"] == "codex":
                from app.worker.queue import enqueue

                enqueue(
                    tx,
                    "codex_auth_cleanup",
                    {"provider_id": id, "revision": p["revision"] + 1},
                    "codex_logout:" + cmd.operation_id,
                )
            tx.conn.execute(delete(providers).where(providers.c.id == id))
            return {"id": id}

        return respond(request, transact(db, cmd, "POST /providers/" + id + "/delete", action))

    @app.post("/api/v1/providers/{id}/test")
    def test_provider(id: str, cmd: ProviderTest, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机测试模型配置", 403)

        def action(tx):
            from app.worker.queue import enqueue

            p = service.provider(tx, id)
            require(
                p["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "模型配置已变化"
            )
            jid = enqueue(
                tx,
                "provider_test",
                {"provider_id": id, "revision": p["revision"], "agent_test": cmd.agent_test},
                "provider_test:" + cmd.operation_id,
                max_attempts=1,
            )
            return {"job_id": jid}

        return respond(request, transact(db, cmd, "POST /providers/" + id + "/test", action))

    @app.get("/api/v1/providers/{id}/models")
    def provider_models(id: str, request: Request):
        features.check_probe(db)
        require(app.state.management, "LOCAL_ONLY", "请在本机读取模型列表", 403)
        with db.engine.connect() as conn:
            library = db.identity(conn)
            p = (
                conn.execute(
                    select(providers).where(
                        providers.c.id == id, providers.c.library_id == library["id"]
                    )
                )
                .mappings()
                .first()
            )
            require(p, "NOT_FOUND", "服务配置不存在", 404)
            p = dict(p)
        if p["kind"] == "codex":
            from . import codex

            result = codex.call(
                db.config, library["id"], id, "models", library_epoch=library["epoch"]
            )
        else:
            from .provider import list_models

            require(p["secret_ref"], "PROVIDER_AUTH_REQUIRED", "请先保存 API Key", 422)
            secret = (db.config.root / "secrets" / p["secret_ref"]).read_text(encoding="utf-8")
            result = list_models(p, secret)
        return response(request, result)

    @app.post("/api/v1/ai/scope-preview")
    def preview(cmd: Question | Analysis | Batch, request: Request):
        from app.infrastructure.uow import locked_tx

        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            tx.source = "api"
            return response(request, scope.review(db, tx, cmd, preview=True))

    @app.post("/api/v1/ai/questions")
    def question(cmd: Question, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /ai/questions",
                lambda tx: service.persist(tx, scope.review(db, tx, cmd)[0]),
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
                lambda tx: service.persist(tx, scope.review(db, tx, cmd)[0]),
                status=202,
            ),
        )

    def snapshot(id, conn=None):
        from contextlib import nullcontext
        with nullcontext(conn) if conn is not None else db.engine.connect() as c:
            library = db.identity(c)
            r = (
                c.execute(select(requests).where(requests.c.id == id, readable(requests, library)))
                .mappings()
                .first()
            )
            require(r, "NOT_FOUND", "请求不存在", 404)
            data = {
                k: r[k]
                for k in [
                    "id",
                    "epoch",
                    "dispatch_state",
                    "session_id",
                    "state",
                    "result_json",
                    "kind",
                    "job_id",
                    "question",
                    "scope_json",
                    "created_at",
                    "provider_id",
                    "provider_revision",
                ]
            }
            data["created_at"] = iso(r["created_at"])
            data["provider_revision"] = str(r["provider_revision"])
            job = (
                c.execute(
                    select(
                        jobs.c.state,
                        jobs.c.last_error,
                        jobs.c.phase,
                        jobs.c.payload_json,
                        jobs.c.progress_current,
                        jobs.c.progress_total,
                    ).where(jobs.c.id == r["job_id"])
                )
                .mappings()
                .first()
            )
            if job:
                origin = job["payload_json"].get("apply_origin")
                if origin and r["epoch"] == library["epoch"] and r["state"] == "completed":
                    data["apply_origin"] = origin
                data["phase"] = job["phase"]
                data["progress_current"] = int(job["progress_current"])
                data["progress_total"] = int(job["progress_total"])
                data["context_summary"] = job["payload_json"].get("context_summary")
                data["selection"] = job["payload_json"].get("selection")
                data["target"] = job["payload_json"].get("target")
                data["workflow"] = job["payload_json"].get("workflow", "general")
                data["provider_snapshot"] = job["payload_json"].get("provider_snapshot")
                data["scope_label"] = job["payload_json"].get("scope_label", "之前选择的资料范围")
                if job["last_error"]:
                    data["error"] = job["last_error"]
            if (
                r["state"] in {"queued", "generating"}
                and job
                and job["state"] in {"failed", "needs_confirmation", "cancelled"}
            ):
                data["state"] = job["state"]
                data["error"] = job["last_error"]
            ev = [
                dict(e)
                for e in c.execute(select(citations).where(citations.c.request_id == id)).mappings()
            ]
            from types import SimpleNamespace
            from .sources import validate
            from app.core.errors import Problem
            for e in ev:
                try:
                    tx = SimpleNamespace(conn=c, lid=library["id"], library=library)
                    if e["source_kind"] == "task" and r["state"] == "completed":
                        from .task_history import compare
                        _, unchanged = compare(tx, id, e)
                        require(unchanged, "SOURCES_CHANGED", "待办内容已变化")
                    else:
                        validate(tx, r, [e])
                except Problem:
                    e.update(excerpt="", title="", path_json=[], metadata_json=None, state="unavailable")
                    data["selection"] = None
                    data.pop("apply_origin", None)
                    if r["dispatch_state"] == "late":
                        data["result_json"] = None
                e["source_revision"] = str(e["source_revision"])
            selection = data.get("selection")
            if selection and not any(e["state"] == "active" and e["note_id"] == selection.get("note_id")
                                     for e in ev):
                data["selection"] = None
            if r["scope_json"].get("include_global"):
                ev.sort(key=lambda e: int(e["evidence_id"][1:]))
            data["evidence"] = ev
            a = c.execute(select(analyses).where(analyses.c.id == id)).mappings().first()
            if a:
                data["analysis"] = {
                    **dict(a),
                    "source_revision": str(a["source_revision"]),
                    "tree_revision": str(a["tree_revision"]),
                }
        return data

    @app.get("/api/v1/ai/history")
    def history(
        request: Request,
        session_id: str | None = None,
        before_id: str | None = None,
        limit: int = Query(50, ge=1, le=100),
    ):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            filters = [
                requests.c.library_id == lib["id"],
                readable(requests, lib),
                requests.c.kind == "question",
            ]
            if session_id:
                filters.append(requests.c.session_id == session_id)
            if before_id:
                before = (
                    conn.execute(select(requests).where(*filters, requests.c.id == before_id))
                    .mappings()
                    .first()
                )
                require(before, "NOT_FOUND", "历史记录已变化，请刷新对话", 404)
                filters.append(
                    (requests.c.created_at < before["created_at"])
                    | ((requests.c.created_at == before["created_at"]) & (requests.c.id < before_id))
                )
            ids = list(
                conn.execute(
                    select(requests.c.id)
                    .where(*filters)
                    .order_by(requests.c.created_at.desc(), requests.c.id.desc())
                    .limit(limit + 1)
                ).scalars()
            )
            items = [snapshot(id, conn) for id in reversed(ids[:limit])]
        return response(
            request,
            {
                "items": items,
                "next_before": ids[limit - 1] if len(ids) > limit else None,
            },
        )

    @app.get("/api/v1/notes/{note_id}/ai-state")
    def note_ai_state(note_id: str, request: Request):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            notes.get(conn, lib["id"], note_id)
            query = (
                select(requests.c.id)
                .join(analyses, analyses.c.id == requests.c.id)
                .where(
                    analyses.c.note_id == note_id,
                    requests.c.library_id == lib["id"],
                    readable(requests, lib),
                )
                .order_by(requests.c.created_at.desc(), requests.c.id.desc())
                .limit(1)
            )
            current_id = conn.scalar(query)
            success_id = conn.scalar(query.where(requests.c.state == "completed"))
            active_id = conn.scalar(
                query.join(jobs, jobs.c.id == requests.c.job_id).where(
                    requests.c.state.in_(["queued", "generating"]),
                    jobs.c.state.in_(["pending", "running", "retry_wait"]),
                )
            )

        def view(id):
            if not id:
                return None
            data = snapshot(id)
            data.pop("evidence", None)
            return data

        return response(
            request,
            {
                "current": view(current_id),
                "active": view(active_id),
                "latest_success": view(success_id),
            },
        )

    @app.get("/api/v1/notes/{note_id}/analysis")
    def latest_analysis(note_id: str, request: Request):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            notes.get(conn, lib["id"], note_id)
            id = conn.execute(
                select(analyses.c.id)
                .join(requests, requests.c.id == analyses.c.id)
                .where(
                    analyses.c.note_id == note_id,
                    requests.c.library_id == lib["id"],
                    readable(requests, lib),
                    requests.c.state == "completed",
                )
                .order_by(requests.c.created_at.desc(), requests.c.id.desc())
                .limit(1)
            ).scalar()
        return response(request, snapshot(id) if id else None)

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
                    select(requests).where(requests.c.id == id, requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch)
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
        from .organization import apply_analysis

        def action(tx):
            scope.check_apply(db, tx, id, cmd)
            return apply_analysis(tx, id, cmd, db=db)

        return respond(request, transact(db, cmd, "POST /ai/analyses/" + id + "/apply", action))

    @app.post("/api/v1/ai/organization/apply")
    def apply_selected(cmd: ApplyGroup, request: Request):
        from .organization import apply_group

        return respond(request, transact(
            db, cmd, "POST /ai/organization/apply", lambda tx: apply_group(db, tx, cmd.items)
        ))

    from .organization_routes import register as register_organization

    register_organization(app, snapshot)
