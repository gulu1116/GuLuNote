"""Request checks, per-request contexts and public API error responses."""

import errno
import hmac
import logging
import time
from logging.handlers import RotatingFileHandler
from urllib.parse import urlparse

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import Problem, require
from app.core.types import uid
from app.http import SESSION_COOKIE, valid_session
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.uow import access
from app.modules import features
from app.platform.lan import private_address


def install_boundary(app, *, lan):
    db = app.state.db
    config = db.config
    management = app.state.management
    logger = logging.getLogger("gulunote")
    if not logger.handlers:
        handler = RotatingFileHandler(
            config.root / "logs/app.log", maxBytes=10 * 1024 * 1024, backupCount=5
        )
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

    @app.exception_handler(Problem)
    async def problem_handler(request, exc):
        return JSONResponse(
            {"error": exc.body(), "meta": {"request_id": request.state.request_id}},
            status_code=exc.status,
        )

    @app.middleware("http")
    async def boundary(request, call_next):
        request.state.request_id = uid()
        started = time.monotonic()
        try:
            headers = request.headers
            address = "http://" + headers.get("host", "")
            try:
                host = urlparse(address).hostname
            except ValueError:
                host = None
            allowed_host = private_address(host) if lan else host in config.hosts
            require(allowed_host, "INVALID_HOST", "访问地址不在允许列表中", 403)
            origin = headers.get("origin")
            allowed_origin = origin == address if lan else origin in config.origins
            require(not origin or allowed_origin, "INVALID_ORIGIN", "请求来源不受信任", 403)
            url = request.url.path
            if url.startswith("/api/v1/") and url not in {
                "/api/v1/bootstrap",
                "/api/v1/health/live",
                "/api/v1/runtime/status",
                "/api/v1/runtime/access",
            }:
                db.gate.check()
            path = url.removeprefix("/api/v1")
            scope = (
                lan_scope.current(config.root, ready_probe=path == "/health/ready") if lan else None
            )
            binding = None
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
                lib = db.current_library()
                cookie = request.cookies.get(SESSION_COOKIE, "")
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
                        headers.get("sec-fetch-site") != "cross-site",
                        "INVALID_ORIGIN",
                        "不允许跨站提交",
                        403,
                    )
                    token = headers.get("x-csrf-token", "")
                    require(
                        token and hmac.compare_digest(token, cookie),
                        "CSRF_FAILED",
                        "会话已过期，请重新连接",
                        403,
                    )
                    binary = url.endswith("/body")
                    expected = "application/octet-stream" if binary else "application/json"
                    require(
                        headers.get("content-type", "").split(";")[0] == expected,
                        "INVALID_CONTENT_TYPE",
                        "请求格式不正确",
                        415,
                    )
                binding = access.set(
                    (lib["id"], lib["epoch"], management, request.method + " " + path, local)
                )
            version = features.requested_version.set(headers.get("X-Feature-Version"))
            context = lan_scope.opening.set(scope)
            try:
                result = await call_next(request)
            finally:
                features.requested_version.reset(version)
                lan_scope.opening.reset(context)
                if binding is not None:
                    access.reset(binding)
        except Problem as e:
            result = await problem_handler(request, e)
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

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        fields = [".".join(map(str, e["loc"])) for e in exc.errors()]
        return await problem_handler(
            request, Problem("INVALID_INPUT", "输入字段不符合要求", 422, details={"fields": fields})
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_handler(request, exc):
        return await problem_handler(
            request, Problem("SERVICE_UNAVAILABLE", "数据库暂不可用，请保留草稿后重试", 503, retryable=True)
        )

    @app.exception_handler(OSError)
    async def storage_error(request, exc):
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
