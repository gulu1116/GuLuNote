from datetime import date, datetime
import re
from typing import Literal, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update, delete, func
from app.core.types import Command, Expected, Counter, now
from app.core.errors import require
from app.infrastructure.uow import transact
from app.infrastructure.schema import settings, libraries
from app.main import response, respond
from app.worker.queue import enqueue
from .schema import tasks, task_links
from . import service


class New(Command):
    title: str = Field(max_length=512)
    description: str = ""
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    due_date: date | None = None
    note_ids: list[str] = []


class Edit(New):
    expected_revision: Counter


class Complete(Expected):
    completed: bool


class Setting(Expected):
    value: Any


DEFAULTS = {
    "version_limit": 20,
    "trash_retention_days": 0,
    "attachment_max_bytes": 5242880,
    "timezone": "Asia/Shanghai",
    "video_extensions": [".mp4", ".webm"],
}


def register(app):
    db = app.state.db

    @app.get("/api/v1/tasks")
    def listing(
        request: Request,
        view: Literal["all", "none", "day", "week", "month", "year"] = "all",
        anchor_date: date | None = None,
        completed: bool | None = None,
        q: str = "",
        cursor: str | None = None,
        limit: int = 30,
    ):
        from app.infrastructure.pagination import page

        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            timezone = (
                c.scalar(
                    select(settings.c.value_json).where(
                        settings.c.library_id == lid, settings.c.key == "timezone"
                    )
                )
                or DEFAULTS["timezone"]
            )
            anchor = anchor_date or datetime.now(ZoneInfo(timezone)).date()
            rows = []
            for t in c.execute(
                select(tasks)
                .where(tasks.c.library_id == lid)
                .order_by(tasks.c.updated_at.desc(), tasks.c.id)
            ).mappings():
                if completed is not None and bool(t["completed_at"]) != completed:
                    continue
                if q.casefold() not in (t["title"] + " " + t["description"]).casefold():
                    continue
                if service.in_view(t, view, anchor):
                    item = service.public(t)
                    item["note_ids"] = list(
                        c.execute(
                            select(task_links.c.note_id).where(task_links.c.task_id == t["id"])
                        ).scalars()
                    )
                    rows.append(item)
        return response(
            request,
            page(
                rows,
                cursor,
                limit,
                [view, str(anchor_date), completed, q, [(r["id"], r["revision"]) for r in rows]],
                (db.config.root / "secrets/session.key").read_bytes(),
            ),
        )

    @app.post("/api/v1/tasks")
    def create(cmd: New, request: Request):
        return respond(request, transact(db, cmd, "POST /tasks", lambda tx: service.save(tx, cmd)))

    @app.put("/api/v1/tasks/{id}")
    def edit(id: str, cmd: Edit, request: Request):
        return respond(
            request, transact(db, cmd, "PUT /tasks/" + id, lambda tx: service.save(tx, cmd, id))
        )

    def change(tx, id, cmd, remove=False):
        t = (
            tx.conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(t, "NOT_FOUND", "事项不存在", 404)
        require(t["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "事项已变化")
        if remove:
            tx.conn.execute(delete(task_links).where(task_links.c.task_id == id))
            tx.conn.execute(delete(tasks).where(tasks.c.id == id))
            for hook in service.delete_hooks:
                hook(tx, id)
        else:
            tx.conn.execute(
                update(tasks)
                .where(tasks.c.id == id)
                .values(
                    completed_at=now() if cmd.completed else None,
                    revision=t["revision"] + 1,
                    updated_at=now(),
                )
            )
        tx.change("task", id, t["revision"] + 1, "delete" if remove else "upsert")
        return {"id": id}

    @app.put("/api/v1/tasks/{id}/completion")
    def completion(id: str, cmd: Complete, request: Request):
        return respond(
            request,
            transact(db, cmd, "PUT /tasks/" + id + "/completion", lambda tx: change(tx, id, cmd)),
        )

    @app.post("/api/v1/tasks/{id}/delete")
    def remove(id: str, cmd: Expected, request: Request):
        return respond(
            request,
            transact(
                db, cmd, "POST /tasks/" + id + "/delete", lambda tx: change(tx, id, cmd, True)
            ),
        )

    @app.get("/api/v1/settings")
    def get_settings(request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            values = {
                k: {"value": v, "revision": "0", "source": "default"} for k, v in DEFAULTS.items()
            }
            for r in c.execute(select(settings).where(settings.c.library_id == lid)).mappings():
                values[r["key"]] = {
                    "value": r["value_json"],
                    "revision": str(r["revision"]),
                    "source": "saved",
                }
        return response(request, values)

    @app.put("/api/v1/settings/{key}")
    def put_setting(key: str, cmd: Setting, request: Request):
        def action(tx):
            require(key in DEFAULTS, "INVALID_INPUT", "未知设置", 422)
            if key in {"version_limit", "attachment_max_bytes"}:
                require(
                    type(cmd.value) is int and cmd.value >= 1,
                    "INVALID_INPUT",
                    "设置值必须为正整数",
                    422,
                )
            if key == "trash_retention_days":
                require(
                    type(cmd.value) is int and cmd.value in {0, 30, 90, 365},
                    "INVALID_INPUT",
                    "保留期限请选择关闭、30、90 或 365 天",
                    422,
                )
            if key == "video_extensions":
                require(
                    isinstance(cmd.value, list)
                    and all(
                        isinstance(s, str) and re.fullmatch(r"\.[A-Za-z0-9]+", s) for s in cmd.value
                    ),
                    "INVALID_INPUT",
                    "扩展名列表无效",
                    422,
                )
            if key == "timezone":
                try:
                    ZoneInfo(cmd.value)
                except (ZoneInfoNotFoundError, TypeError, ValueError):
                    require(False, "INVALID_INPUT", "时区无效", 422)
                tx.conn.execute(
                    update(libraries).where(libraries.c.id == tx.lid).values(timezone=cmd.value)
                )
            row = (
                tx.conn.execute(
                    select(settings).where(settings.c.library_id == tx.lid, settings.c.key == key)
                )
                .mappings()
                .first()
            )
            rev = row["revision"] if row else 0
            require(int(cmd.expected_revision) == rev, "REVISION_CONFLICT", "设置已变化")
            if row:
                tx.conn.execute(
                    update(settings)
                    .where(settings.c.library_id == tx.lid, settings.c.key == key)
                    .values(value_json=cmd.value, revision=rev + 1)
                )
            else:
                tx.conn.execute(
                    settings.insert().values(
                        library_id=tx.lid, key=key, value_json=cmd.value, revision=1
                    )
                )
            jid = (
                enqueue(tx, "history_prune", {}, "prune:" + cmd.operation_id)
                if key == "version_limit"
                else None
            )
            tx.change("settings", tx.lid, rev + 1, "settings_changed")
            return {"revision": str(rev + 1), "job_id": jid}

        return respond(request, transact(db, cmd, "PUT /settings/" + key, action))

    @app.get("/api/v1/dashboard/summary")
    def dashboard(request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            count = c.scalar(
                select(func.count())
                .select_from(tasks)
                .where(tasks.c.library_id == lid, tasks.c.completed_at.is_(None))
            )
        return response(request, {"incomplete_tasks": count})
