from app import __version__
import hashlib
import hmac
import logging
import secrets
import time
import os
from logging.handlers import RotatingFileHandler
from urllib.parse import urlparse
from app.modules import features
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from app.core.config import Config
from app.core.errors import Problem, require
from app.core.types import Empty, uid, iso
from app.infrastructure.db import Database
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.schema import jobs, heads
from app.infrastructure.uow import Ack, transact, access, locked_tx, lookup
from app.worker.queue import TERMINAL


def response(request, data, epoch=None, status=200, replayed=False):
    return JSONResponse(
        {
            "data": data,
            "meta": {
                "request_id": request.state.request_id,
                **({"library_epoch": epoch} if epoch else {}),
            },
        },
        status_code=status,
        headers={
            "X-Operation-Replayed": "true" if replayed else "false",
            "Cache-Control": "no-store",
        },
    )


def respond(request, ack: Ack):
    return response(request, ack.data, ack.epoch, ack.status, ack.replayed)


def valid_session(token, secret, lib, management):
    try:
        raw, signature = token.rsplit(".", 1)
        stamp, lid, epoch, scope, nonce = raw.split(":")
        return (
            (lid, epoch, scope) == (lib["id"], lib["epoch"], str(int(management)))
            and 0 <= time.time() - int(stamp) < 86400
            and hmac.compare_digest(
                signature, hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
            )
        )
    except (ValueError, TypeError):
        return False


def create_app(config=None, management=False, lan=False):
    require(not (management and lan), "LOCAL_ONLY", "LAN cannot manage the server", 403)
    config = config or Config.load()
    db = Database(config)
    db.gate.check()
    db.verify()
    session_secret(config.root)
    app = FastAPI(title="GuLuNote", version=__version__)
    app.state.db = db
    app.state.management = management
    logger = logging.getLogger("gulunote")
    if not logger.handlers:
        handler = RotatingFileHandler(
            config.root / "logs/app.log", maxBytes=10 * 1024 * 1024, backupCount=5
        )
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

    @app.middleware("http")
    async def boundary(request, call_next):
        request.state.request_id = uid()
        started = time.monotonic()
        try:
            try:
                host = urlparse("http://" + request.headers.get("host", "")).hostname
            except ValueError:
                host = None
            from app.platform.lan import private_address

            allowed_host = private_address(host) if lan else host in config.hosts
            require(allowed_host, "INVALID_HOST", "访问地址不在允许列表中", 403)
            origin = request.headers.get("origin")
            allowed_origin = (
                origin == "http://" + request.headers.get("host", "")
                if lan
                else origin in config.origins
            )
            require(not origin or allowed_origin, "INVALID_ORIGIN", "请求来源不受信任", 403)
            if request.url.path.startswith("/api/v1/") and request.url.path not in {
                "/api/v1/bootstrap",
                "/api/v1/health/live",
                "/api/v1/runtime/status",
                "/api/v1/runtime/access",
            }:
                db.gate.check()
            path = request.url.path.removeprefix("/api/v1")
            scope = (
                lan_scope.current(config.root, ready_probe=path == "/health/ready") if lan else None
            )
            writing = request.method in {"POST", "PUT", "PATCH", "DELETE"}
            if writing or path.startswith("/operations/"):
                local = path.startswith(
                    (
                        "/settings/",
                        "/providers",
                        "/runtime/",
                        "/deletions",
                        "/deletion-previews",
                        "/trash/previews",
                        "/ai/organization/rules",
                        "/ai/classification/preferences",
                        "/backup",
                        "/restore",
                        "/migration",
                    )
                )
                require(not local or management, "LOCAL_ONLY", "Use the management endpoint", 403)
                with db.engine.connect() as conn:
                    lib = db.identity(conn)
                cookie = request.cookies.get("gulunote_session", "")
                require(
                    valid_session(
                        cookie,
                        lan_scope.scoped(session_secret(config.root), scope),
                        lib,
                        management,
                    ),
                    "CSRF_FAILED",
                    "Reconnect to the library",
                    403,
                )

            if writing:
                require(
                    request.headers.get("sec-fetch-site") not in {"cross-site"},
                    "INVALID_ORIGIN",
                    "不允许跨站提交",
                    403,
                )
                token = request.headers.get("x-csrf-token", "")
                cookie = request.cookies.get("gulunote_session", "")
                require(
                    token and hmac.compare_digest(token, cookie),
                    "CSRF_FAILED",
                    "会话已过期，请重新连接",
                    403,
                )
                binary = request.url.path.endswith("/body")
                expected = "application/octet-stream" if binary else "application/json"
                require(
                    request.headers.get("content-type", "").split(";")[0] == expected,
                    "INVALID_CONTENT_TYPE",
                    "请求格式不正确",
                    415,
                )
            if writing or path.startswith("/operations/"):
                binding = access.set(
                    (lib["id"], lib["epoch"], management, request.method + " " + path, local)
                )
            version = features.requested_version.set(request.headers.get("X-Feature-Version"))
            context = lan_scope.opening.set(scope)
            try:
                result = await call_next(request)
            finally:
                features.requested_version.reset(version)
                lan_scope.opening.reset(context)
                if writing or path.startswith("/operations/"):
                    access.reset(binding)
        except Problem as e:
            result = JSONResponse(
                {"error": e.body(), "meta": {"request_id": request.state.request_id}},
                status_code=e.status,
            )
        logger.info(
            '{"request_id":"%s","method":"%s","status":%d,"duration_ms":%.1f}',
            request.state.request_id,
            request.method,
            result.status_code,
            (time.monotonic() - started) * 1000,
        )
        result.headers["X-Request-ID"] = request.state.request_id
        result.headers["X-Content-Type-Options"] = "nosniff"
        return result

    @app.exception_handler(Problem)
    async def problem_handler(request, exc):
        return JSONResponse(
            {"error": exc.body(), "meta": {"request_id": request.state.request_id}},
            status_code=exc.status,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        fields = [".".join(map(str, e["loc"])) for e in exc.errors()]
        return JSONResponse(
            {
                "error": {
                    "code": "INVALID_INPUT",
                    "message": "输入字段不符合要求",
                    "retryable": False,
                    "details": {"fields": fields},
                },
                "meta": {"request_id": request.state.request_id},
            },
            status_code=422,
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_handler(request, exc):
        return JSONResponse(
            {
                "error": {
                    "code": "SERVICE_UNAVAILABLE",
                    "message": "数据库暂不可用，请保留草稿后重试",
                    "retryable": True,
                    "details": {},
                },
                "meta": {"request_id": request.state.request_id},
            },
            status_code=503,
        )

    @app.exception_handler(OSError)
    async def storage_error(request: Request, exc: OSError):
        import errno

        full = exc.errno in {errno.ENOSPC, errno.EDQUOT}
        logger.error(
            "storage_unavailable request_id=%s errno=%s", request.state.request_id, exc.errno
        )
        return JSONResponse(
            {
                "error": {
                    "code": "STORAGE_FULL" if full else "STORAGE_UNAVAILABLE",
                    "message": "存储空间不足，请保留草稿并释放空间后重试"
                    if full
                    else "文件暂不可用，请保留草稿并检查存储后重试",
                    "retryable": True,
                    "request_id": request.state.request_id,
                }
            },
            status_code=507 if full else 503,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/health/live")
    def live(request: Request):
        return response(request, {"live": True})

    @app.get("/api/v1/health/ready")
    def ready(request: Request):
        db.gate.check()
        with db.engine.connect() as c:
            schema = c.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            lib = db.identity(c)
        return response(request, {"ready": True, "schema_version": schema}, lib["epoch"])

    @app.get("/api/v1/bootstrap")
    def bootstrap(request: Request):
        with db.engine.connect() as c:
            lib = db.identity(c)
            schema = c.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            head = c.execute(select(heads).where(heads.c.library_id == lib["id"])).mappings().one()
            config_values, feature_state = features.read(c, lib)
            sections = []
            if (
                "sections"
                in __import__("app.infrastructure.schema", fromlist=["metadata"]).metadata.tables
            ):
                from app.infrastructure.schema import metadata

                sections = [
                    dict(r)
                    for r in c.execute(
                        select(metadata.tables["sections"]).where(
                            metadata.tables["sections"].c.library_id == lib["id"]
                        )
                    ).mappings()
                ]
        secret = lan_scope.scoped(session_secret(config.root), lan_scope.opening.get())
        token = request.cookies.get("gulunote_session", "")
        if not valid_session(token, secret, lib, management):
            raw = f"{int(time.time())}:{lib['id']}:{lib['epoch']}:{int(management)}:{secrets.token_hex(16)}"
            token = raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
        out = response(
            request,
            {
                "library_id": lib["id"],
                "library_epoch": lib["epoch"],
                "schema_version": schema,
                "api_version": "1",
                "timezone": lib["timezone"],
                "sections_ready": bool(sections),
                "sections": sections,
                "authorization_version": str(head["authorization_version"]),
                "tree_revision": str(head["tree_revision"]),
                "capabilities": {
                    **{k: config_values[k]["value"] for k in features.ACTIONS},
                    "task_actions_v1": True,
                    "edit_token_v1": True,
                    "note_recovery_v1": True,
                    "notes": bool(sections),
                    "lifecycle": True,
                    "lazy_notes": True,
                    "assets": hasattr(app.state, "assets_ready"),
                    "ai": hasattr(app.state, "ai_ready") and feature_state["ai"],
                    "feature_state": feature_state,
                    "settings_batch_v1": True,
                    "management": management,
                    "desktop_management": management and bool(os.getenv("GULUNOTE_DESKTOP_ROOT")),
                },
                "maintenance": {"active": db.gate.intent.exists()},
                "csrf_token": token,
            },
            lib["epoch"],
        )
        out.set_cookie(
            "gulunote_session",
            token,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return out

    @app.get("/api/v1/operations/{operation_id}")
    def operation(operation_id: str, library_epoch: str, request: Request):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            require(library_epoch == tx.epoch, "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
            row = lookup(tx, operation_id)
            if not row:
                return response(request, {"state": "unknown"}, tx.epoch)
            return response(
                request,
                {
                    "state": "committed",
                    "result": row["response_json"],
                    "status": row["http_status"],
                },
                tx.epoch,
                replayed=True,
            )

    @app.get("/api/v1/runtime/status")
    def runtime_status(request: Request):
        with db.engine.connect() as c:
            latest = c.execute(
                select(jobs.c.heartbeat_at).order_by(jobs.c.heartbeat_at.desc()).limit(1)
            ).scalar()
        return response(
            request,
            {
                "api": "running",
                "worker_last_heartbeat": iso(latest),
                "maintenance": db.gate.intent.exists(),
            },
        )

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: str, request: Request):
        with db.engine.connect() as c:
            lib = db.identity(c)
            j = (
                c.execute(
                    select(jobs).where(
                        jobs.c.id == job_id,
                        jobs.c.library_id == lib["id"],
                        jobs.c.epoch == lib["epoch"],
                    )
                )
                .mappings()
                .first()
            )
            require(j, "NOT_FOUND", "任务不存在", 404)
            result = {
                k: j[k] for k in ["id", "state", "phase", "attempt", "last_error", "result_json"]
            }
            result.update(
                current=str(j["progress_current"]),
                total=str(j["progress_total"]),
                can_cancel=j["type"] != "delete" and j["state"] not in TERMINAL,
            )
        return response(request, result, lib["epoch"])

    @app.get("/api/v1/jobs")
    def list_jobs(request: Request, cursor: str | None = None, limit: int = 30):
        from app.infrastructure.pagination import page

        with db.engine.connect() as c:
            lib = db.identity(c)
            rows = [
                dict(r)
                for r in c.execute(
                    select(
                        jobs.c.id,
                        jobs.c.type,
                        jobs.c.state,
                        jobs.c.phase,
                        jobs.c.last_error,
                        jobs.c.result_json,
                        jobs.c.created_at,
                        jobs.c.payload_json,
                    )
                    .where(jobs.c.library_id == lib["id"], jobs.c.epoch == lib["epoch"])
                    .order_by(jobs.c.created_at.desc(), jobs.c.id)
                ).mappings()
            ]
            for r in rows:
                r["created_at"] = iso(r["created_at"])
                payload = r.pop("payload_json")
                if r["type"] in {"ai_question", "ai_analysis"}:
                    from app.modules.ai.schema import requests as ai_requests

                    title = c.scalar(
                        select(ai_requests.c.question).where(ai_requests.c.job_id == r["id"])
                    )
                    scope = c.scalar(
                        select(ai_requests.c.scope_json).where(ai_requests.c.job_id == r["id"])
                    )
                    if r["type"] == "ai_analysis" and scope and scope.get("note_ids"):
                        r["result_url"] = "/notes/" + scope["note_ids"][0] + "?analysis=1"
                    r["summary"] = ("问答：" if r["type"] == "ai_question" else "笔记分析：") + (
                        title or "已失效的资料"
                    )[:100]
                elif r["type"] == "provider_test":
                    from app.modules.ai.schema import providers

                    title = c.scalar(
                        select(providers.c.display_name).where(
                            providers.c.id == payload.get("provider_id")
                        )
                    )
                    r["summary"] = (
                        "知识库能力测试：" if payload.get("agent_test") else "连接测试："
                    ) + (title or "已删除的服务")
        return response(
            request, page(rows, cursor, limit, "jobs", session_secret(config.root)), lib["epoch"]
        )

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, command: Empty, request: Request):
        def execute(tx):
            j = (
                tx.conn.execute(
                    select(jobs).where(
                        jobs.c.id == job_id, jobs.c.library_id == tx.lid, jobs.c.epoch == tx.epoch
                    )
                )
                .mappings()
                .first()
            )
            require(j, "NOT_FOUND", "任务不存在", 404)
            require(
                j["type"] != "delete", "CANCEL_NOT_ALLOWED", "已确认的删除只能继续清理，不能撤销"
            )
            if j["state"] not in TERMINAL:
                tx.conn.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(state="cancelled", cancel_requested=True)
                )
                if j["type"] == "export":
                    from app.modules.transfer.service import release_pins
                    from app.modules.transfer.schema import transfers

                    tid = j["payload_json"]["transfer_id"]
                    release_pins(tx, tid)
                    tx.conn.execute(
                        update(transfers).where(transfers.c.id == tid).values(state="cancelled")
                    )
            return {
                "job_id": job_id,
                "state": "cancelled" if j["state"] not in TERMINAL else j["state"],
            }

        return respond(request, transact(db, command, "POST /jobs/" + job_id + "/cancel", execute))

    # Explicit module registration; imports do not create databases or make external calls.
    import importlib.util

    for name in ["catalog", "notes", "assets", "search", "tasks", "projects", "resources", "templates", "reminders", "routines", "writing", "occasions", "captures", "sync", "ai", "transfer"]:
        module = f"app.modules.{name}.routes"
        try:
            spec = importlib.util.find_spec(module)
        except ModuleNotFoundError:
            continue
        if spec:
            importlib.import_module(module).register(app)
    from app.modules.captures import inline
    from app.modules.notes import service as notes
    if inline.saved not in notes.save_hooks:
        notes.save_hooks.append(inline.saved)
    if config.front.exists():
        from fastapi.responses import FileResponse

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str):
            require(not path.startswith("api/"), "NOT_FOUND", "接口不存在", 404)
            target = (config.front / path).resolve()
            require(target.is_relative_to(config.front), "INVALID_INPUT", "路径无效", 422)
            if path.startswith("assets/") or target.suffix:
                require(target.is_file(), "NOT_FOUND", "资源不存在", 404)
            target = target if target.is_file() else config.front / "index.html"
            return FileResponse(target, headers={"Cache-Control": "no-cache"})

    return app


# Factories are used by uvicorn so importing schemas for migration needs no live DB.
def api():
    return create_app()


def admin():
    return create_app(management=True)


def lan():
    return create_app(lan=True)
