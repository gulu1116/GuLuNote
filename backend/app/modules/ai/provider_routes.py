"""Local model settings and tests. Account authorization is handled by auth_routes."""

import os
from typing import Literal
from fastapi import Request
from pydantic import Field
from sqlalchemy import delete, select
from app.core.errors import require
from app.core.types import Command, Counter, Expected, uid
from app.http import response, write_command
from app.modules import features
from app.worker.jobs import enqueue
from . import configuration
from .provider import list_models, normalize_endpoint, validate_endpoint
from .schema import providers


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


def provider_values(cmd, mode):
    """Normalize before hashing the command. Creation and editing persist the same fields."""
    cmd.display_name = cmd.display_name.strip()
    cmd.model = cmd.model.strip()
    require(bool(cmd.display_name), "INVALID_INPUT", "请输入服务名称", 422)
    if cmd.kind == "openai_compatible_chat_completions":
        cmd.endpoint = normalize_endpoint(cmd.endpoint)
        validate_endpoint(cmd.endpoint, mode)
        allowed = {"temperature", "max_tokens", "agent_mode"}
    elif cmd.kind == "codex":
        require(not cmd.endpoint, "INVALID_INPUT", "Codex 官方账号不使用自定义 API 地址", 422)
        allowed = {"agent_mode"}
    else:
        allowed = {"scenario"}
    require(cmd.parameters.keys() <= allowed, "INVALID_INPUT", "模型参数未登记", 422)
    for key, value in cmd.parameters.items():
        valid = {
            "agent_mode": isinstance(value, bool),
            "temperature": type(value) in {int, float} and 0 <= value <= 2,
            "max_tokens": type(value) is int and 1 <= value <= 32768,
            "scenario": isinstance(value, str),
        }[key]
        require(valid, "INVALID_INPUT", "模型参数格式或范围不正确", 422)
    return dict(
        display_name=cmd.display_name, kind=cmd.kind, endpoint=cmd.endpoint,
        model=cmd.model, parameters_json=cmd.parameters,
    )


class ProviderTest(Expected):
    agent_test: bool = False


def register(app):
    db = app.state.db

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
            statuses = configuration.test_statuses(c, library, rows)
            for r in rows:
                basic = statuses[r["id"]].get(False)
                agent_state = statuses[r["id"]].get(True)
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
        values = provider_values(cmd, db.config.mode)

        def action(tx):
            id = uid()
            tx.conn.execute(providers.insert().values(id=id, library_id=tx.lid, revision=1, **values))
            return {"id": id, "revision": "1"}

        return write_command(request, cmd, action)

    @app.post("/api/v1/providers/{id}/credentials")
    def credentials(id: str, cmd: Credential, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机配置密钥", 403)

        def action(tx):
            p = configuration.provider(tx, id)
            require(
                p["kind"] == "openai_compatible_chat_completions",
                "INVALID_INPUT",
                "此配置不使用 API 密钥",
                422,
            )
            configuration.check_revision(p, cmd.expected_revision)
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
            revision = configuration.revise(tx, p, secret_ref=ref)
            return {"key_configured": bool(ref), "revision": revision}

        # Do not persist a plaintext credential in the operation payload hash or receipt.
        return write_command(request, cmd, action)

    @app.put("/api/v1/providers/{id}")
    def edit_provider(id: str, cmd: EditProvider, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)
        values = provider_values(cmd, db.config.mode)

        def action(tx):
            p = configuration.provider(tx, id)
            require(p["kind"] == cmd.kind, "INVALID_INPUT", "切换接入方式请新建配置", 422)
            configuration.check_revision(p, cmd.expected_revision)
            secret = p["secret_ref"] if p["endpoint"] == cmd.endpoint else None
            revision = configuration.revise(tx, p, secret_ref=secret, **values)
            return {"id": id, "revision": revision}

        return write_command(request, cmd, action)

    @app.post("/api/v1/providers/{id}/delete")
    def delete_provider(id: str, cmd: Expected, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机管理模型配置", 403)

        def action(tx):
            p = configuration.provider(tx, id)
            configuration.check_revision(p, cmd.expected_revision)
            configuration.cancel_requests(tx, id)
            if p["kind"] == "codex":
                enqueue(
                    tx,
                    "codex_auth_cleanup",
                    {"provider_id": id, "revision": p["revision"] + 1},
                    "codex_logout:" + cmd.operation_id,
                )
            tx.conn.execute(delete(providers).where(providers.c.id == id))
            return {"id": id}

        return write_command(request, cmd, action)

    @app.post("/api/v1/providers/{id}/test")
    def test_provider(id: str, cmd: ProviderTest, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在本机测试模型配置", 403)

        def action(tx):
            p = configuration.provider(tx, id)
            configuration.check_revision(p, cmd.expected_revision)
            jid = enqueue(
                tx,
                "provider_test",
                {"provider_id": id, "revision": p["revision"], "agent_test": cmd.agent_test},
                "provider_test:" + cmd.operation_id,
                max_attempts=1,
            )
            return {"job_id": jid}

        return write_command(request, cmd, action)

    @app.get("/api/v1/providers/{id}/models")
    def provider_models(id: str, request: Request):
        features.check_probe(db)
        require(app.state.management, "LOCAL_ONLY", "请在本机读取模型列表", 403)
        with db.engine.connect() as conn:
            library = db.identity(conn)
            p = configuration.find(conn, library["id"], id)
            require(p, "NOT_FOUND", "服务配置不存在", 404)
            p = dict(p)
        if p["kind"] == "codex":
            from . import codex

            result = codex.call(
                db.config, library["id"], id, "models", library_epoch=library["epoch"]
            )
        else:
            require(p["secret_ref"], "PROVIDER_AUTH_REQUIRED", "请先保存 API Key", 422)
            secret = (db.config.root / "secrets" / p["secret_ref"]).read_text(encoding="utf-8")
            result = list_models(p, secret)
        return response(request, result)
