from typing import Literal
from pydantic import Field
from fastapi import Request
from app.modules import features
from sqlalchemy import select, update
from app.core.types import Command, Empty, Counter, uid, now, iso, name_parts
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import Tx
from app.operations import transact
from app.infrastructure.schema import jobs, heads
from app.modules.catalog.service import folder
from . import configuration
from .schema import rules
from . import automation


class Rule(Command):
    id: str | None = None
    expected_revision: Counter = "0"
    name: str = Field(min_length=1, max_length=128)
    source_folder_id: str
    provider_id: str
    mode: Literal["suggest", "organize"] = "suggest"
    target_folder_id: str | None = None
    keywords: list[str] = Field(default_factory=list, max_length=8)
    tag_names: list[str] = Field(default_factory=list, max_length=10)
    enabled: bool = False
    daily_limit: int = Field(default=20, ge=1, le=100)


def register(app):
    db = app.state.db

    @app.get("/api/v1/ai/organization/rules")
    def listing(request: Request, preview: str | None = None):
        with db.engine.connect() as conn:
            library = db.identity(conn)
            lid = library["id"]
            head = conn.execute(select(heads).where(heads.c.library_id == lid)).mappings().one()
            tx = Tx(conn, library, head)
            state = features.read(conn, library)[1]
            if preview:
                require(app.state.management, "LOCAL_ONLY", "请在服务电脑管理自动整理规则", 403)
                features.authorize(tx, automatic=True)
                result, _ = automation.preview(db, tx, automation.get_rule(tx, preview))
                return response(request, result)
            rows = [
                dict(r)
                for r in conn.execute(select(rules).where(rules.c.library_id == lid)).mappings()
            ]
            for r in rows:
                r["approved"] = bool(
                    r["enabled"]
                    and state["automation"]
                    and r["provider_id"] in state["verified"]
                    and automation.approved(tx, r)
                )
                r["revision"] = str(r["revision"])
                r["created_at"] = iso(r["created_at"])
        return response(
            request,
            {
                "items": rows,
                "can_manage": app.state.management,
                "ai": state["ai"],
                "automation": state["automation"],
                "verified": state["verified"],
            },
        )

    @app.post("/api/v1/ai/organization/rules")
    def save(cmd: Rule, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在服务电脑管理自动整理规则", 403)

        def action(tx):
            if cmd.enabled:
                state = features.authorize(tx, automatic=True)
                require(
                    cmd.provider_id in state["verified"],
                    "UNVERIFIED",
                    "请先测试当前服务的连接",
                    403,
                )
            old = automation.get_rule(tx, cmd.id) if cmd.id else None
            # It must remain possible to pause a rule after removing its service or folder.
            pausing = (
                old
                and not cmd.enabled
                and old["enabled"]
                and all(
                    old[key] == getattr(cmd, key)
                    for key in (
                        "name",
                        "provider_id",
                        "source_folder_id",
                        "mode",
                        "target_folder_id",
                        "daily_limit",
                    )
                )
                and cmd.keywords == old["keywords_json"]
                and cmd.tag_names == old["tag_names_json"]
            )
            if not pausing:
                configuration.provider(tx, cmd.provider_id)
                folder(tx.conn, tx.lid, cmd.source_folder_id)
            require(
                all(isinstance(w, str) and 0 < len(w.strip()) <= 128 for w in cmd.keywords),
                "INVALID_INPUT",
                "关键词不能为空且不能过长",
                422,
            )
            for name in cmd.tag_names:
                name_parts(name, 128)
            if cmd.mode == "organize":
                require(
                    cmd.target_folder_id
                    and cmd.target_folder_id != cmd.source_folder_id
                    and cmd.keywords,
                    "INVALID_INPUT",
                    "自动移动需要明确的关键词和不同的目标目录",
                    422,
                )
                from .classification import destination

                if not pausing:
                    destination(tx, cmd.target_folder_id)
            else:
                require(
                    not cmd.target_folder_id, "INVALID_INPUT", "建议模式不设置自动移动目标", 422
                )
            require(
                (old["revision"] if old else 0) == int(cmd.expected_revision),
                "REVISION_CONFLICT",
                "规则已变化，请刷新",
            )
            id = cmd.id or uid()
            values = dict(
                name=cmd.name.strip(),
                source_folder_id=cmd.source_folder_id,
                provider_id=cmd.provider_id,
                mode=cmd.mode,
                target_folder_id=cmd.target_folder_id,
                keywords_json=[w.strip() for w in cmd.keywords],
                tag_names_json=list(
                    dict.fromkeys(name_parts(name, 128)[0] for name in cmd.tag_names)
                ),
                enabled=cmd.enabled,
                daily_limit=cmd.daily_limit,
                revision=(old["revision"] + 1 if old else 1),
            )
            require(bool(values["name"]), "INVALID_INPUT", "规则名称不能为空", 422)
            if old:
                tx.conn.execute(update(rules).where(rules.c.id == id).values(**values))
                tx.conn.execute(
                    update(jobs)
                    .where(
                        jobs.c.library_id == tx.lid,
                        jobs.c.payload_json["rule_id"].as_string() == id,
                        jobs.c.state.in_(["pending", "running", "retry_wait"]),
                    )
                    .values(state="cancelled", cancel_requested=True)
                )
            else:
                tx.conn.execute(
                    rules.insert().values(id=id, library_id=tx.lid, created_at=now(), **values)
                )
            from app.modules.workspace_settings import store

            store(
                tx,
                "rule_scope_" + id,
                automation.grant(tx, dict(id=id, **values)) if cmd.enabled else "",
            )
            return {"id": id, "revision": str(values["revision"])}

        return respond(request, transact(db, cmd, "POST /ai/organization/rules", action))

    @app.post("/api/v1/ai/organization/rules/{id}/run")
    def run(id: str, cmd: Empty, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在服务电脑管理自动整理规则", 403)

        def action(tx):
            features.authorize(tx, automatic=True)
            rule = automation.get_rule(tx, id)
            require(rule["enabled"], "RULE_PAUSED", "请先启用规则", 422)
            view, selected = automation.preview(db, tx, rule)
            require(
                (not selected and not cmd.edit_token) or cmd.edit_token == view["edit_token"],
                "PREVIEW_CHANGED",
                "匹配笔记或规则已变化，请重新预览",
            )
            queued = [automation.schedule(tx, rule, note, cmd.operation_id) for note in selected]
            require(all(queued), "RULE_CHANGED", "规则已变化，请重新确认")
            return {"queued": len(queued)}

        return respond(
            request, transact(db, cmd, "POST /ai/organization/rules/" + id + "/run", action)
        )
