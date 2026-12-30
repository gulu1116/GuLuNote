"""Local-only official sign-in controls. Login secrets never enter operation receipts."""

from fastapi import Request
from typing import Literal
from app.modules import features
from app.core.errors import require
from app.core.types import Expected
from app.operations import transact
from app.http import response
from app.infrastructure.db import library_row
from . import configuration
from . import codex
from .request_jobs import cancel_requests
from .schema import providers


class Login(Expected):
    method: Literal["device", "browser"] = "device"


def register(app):
    db = app.state.db

    def lookup(id):
        require(app.state.management, "LOCAL_ONLY", "请在电脑本机管理 Codex 授权", 403)
        with db.read_library() as (conn, library):
            p = library_row(conn, library["id"], providers, id, columns=configuration.VERSION_FIELDS)
            require(p and p["kind"] == "codex", "NOT_FOUND", "Codex 配置不存在", 404)
            return library, str(p["revision"])

    @app.get("/api/v1/providers/{id}/codex/status")
    def status(id: str, request: Request):
        features.check_probe(db)
        library, revision = lookup(id)
        data = codex.call(db.config, library["id"], id, "status", library_epoch=library["epoch"])
        return response(request, {**data, "revision": revision})

    @app.get("/api/v1/providers/{id}/codex/models")
    def models(id: str, request: Request):
        features.check_probe(db)
        library, _ = lookup(id)
        return response(
            request,
            codex.call(db.config, library["id"], id, "models", library_epoch=library["epoch"]),
        )

    def control(id, cmd, request, action):
        lookup(id)

        def reserve(tx):
            if action in {"login", "browser_login"}:
                features.authorize(tx)
            p = configuration.provider(tx, id)
            require(p["kind"] == "codex", "NOT_FOUND", "Codex 配置不存在", 404)
            configuration.check_revision(p, cmd.expected_revision, "配置已改变，请刷新")
            cancel_requests(tx, id, by_provider=True)
            return {"library_id": tx.lid, "revision": configuration.revise(tx, p)}

        ack = transact(db, cmd, f"POST /providers/{id}/codex/{action}", reserve)
        if ack.replayed:
            return response(request, ack.data, ack.epoch, replayed=True)
        library, revision = lookup(id)
        require(
            revision == ack.data["revision"] and library["epoch"] == ack.epoch,
            "REVISION_CONFLICT",
            "这项授权操作已过期，请刷新",
        )
        if action in {"login", "browser_login"}:
            features.check_probe(db)
        data = codex.call(
            db.config,
            library["id"],
            id,
            action,
            library_epoch=ack.epoch,
            operation_id=cmd.operation_id,
            revision=ack.data["revision"],
        )
        return response(
            request, {**data, "revision": ack.data["revision"]}, ack.epoch, replayed=ack.replayed
        )

    @app.post("/api/v1/providers/{id}/codex/login")
    def login(id: str, cmd: Login, request: Request):
        require(request.headers.get("X-Confirm-Login") == id, "CONFIRM_REQUIRED", "Confirm login locally", 409)
        return control(id, cmd, request, "browser_login" if cmd.method == "browser" else "login")

    @app.post("/api/v1/providers/{id}/codex/cancel-login")
    def cancel(id: str, cmd: Expected, request: Request):
        return control(id, cmd, request, "cancel_login")

    @app.post("/api/v1/providers/{id}/codex/logout")
    def logout(id: str, cmd: Expected, request: Request):
        return control(id, cmd, request, "logout")
