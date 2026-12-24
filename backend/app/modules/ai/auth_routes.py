"""Local-only official sign-in controls. Login secrets never enter operation receipts."""

from fastapi import Request
from typing import Literal
from app.modules import features
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import Expected
from app.infrastructure.schema import jobs
from app.infrastructure.uow import transact
from app.main import response
from . import codex, service
from .schema import providers, requests


class Login(Expected):
    method: Literal["device", "browser"] = "device"


def register(app):
    db = app.state.db

    def lookup(id):
        require(app.state.management, "LOCAL_ONLY", "请在电脑本机管理 Codex 授权", 403)
        with db.engine.connect() as conn:
            library = dict(db.identity(conn))
            p = (
                conn.execute(
                    select(providers).where(
                        providers.c.id == id, providers.c.library_id == library["id"]
                    )
                )
                .mappings()
                .first()
            )
            require(p and p["kind"] == "codex", "NOT_FOUND", "Codex 配置不存在", 404)
            return library, dict(p)

    @app.get("/api/v1/providers/{id}/codex/status")
    def status(id: str, request: Request):
        features.check_probe(db)
        library, p = lookup(id)
        data = codex.call(db.config, library["id"], id, "status", library_epoch=library["epoch"])
        return response(request, {**data, "revision": str(p["revision"])})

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
            p = service.provider(tx, id)
            require(p["kind"] == "codex", "NOT_FOUND", "Codex 配置不存在", 404)
            require(
                p["revision"] == int(cmd.expected_revision),
                "REVISION_CONFLICT",
                "配置已改变，请刷新",
            )
            active = list(
                tx.conn.execute(
                    select(requests.c.job_id).where(
                        requests.c.provider_id == id,
                        requests.c.library_id == tx.lid,
                        requests.c.state.in_(["queued", "generating"]),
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
            tx.conn.execute(
                update(providers).where(providers.c.id == id).values(revision=p["revision"] + 1)
            )
            return {"library_id": tx.lid, "revision": str(p["revision"] + 1)}

        ack = transact(db, cmd, f"POST /providers/{id}/codex/{action}", reserve)
        if ack.replayed:
            return response(request, ack.data, ack.epoch, replayed=True)
        library, p = lookup(id)
        require(
            str(p["revision"]) == ack.data["revision"] and library["epoch"] == ack.epoch,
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
