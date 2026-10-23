import base64
import json
import hmac
import hashlib
from fastapi import Request
from sqlalchemy import select
from app.core.errors import require, Problem
from app.core.types import canonical, Command
from app.infrastructure.schema import changes, heads
from app.infrastructure.runtime_gate import atomic_json
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules.notes.service import get
from typing import Literal


class LAN(Command):
    action: Literal["enable", "disable"]


def register(app):
    db = app.state.db
    secret = (db.config.root / "secrets/session.key").read_bytes()

    def encode(d):
        raw = base64.urlsafe_b64encode(canonical(d).encode()).decode()
        return raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()

    def decode(token):
        try:
            raw, sig = token.split(".")
            require(
                hmac.compare_digest(
                    sig, hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
                ),
                "INVALID_CURSOR",
                "游标无效",
                422,
            )
            return json.loads(base64.urlsafe_b64decode(raw))
        except (ValueError, KeyError):
            require(False, "INVALID_CURSOR", "游标无效", 422)

    @app.get("/api/v1/sync/changes")
    def pull(
        request: Request,
        cursor: str | None = None,
        window_token: str | None = None,
        limit: int = 100,
    ):
        require(1 <= limit <= 100, "INVALID_INPUT", "分页数量无效", 422)
        with db.engine.connect() as c:
            lib = db.identity(c)
            head = c.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lib["id"]))
            previous = decode(cursor) if cursor else {"epoch": lib["epoch"], "seq": 0}
            require(previous["epoch"] == lib["epoch"], "LIBRARY_EPOCH_CHANGED", "旧同步游标已隔离")
            w = decode(window_token) if window_token else {"epoch": lib["epoch"], "upper": head}
            require(
                w["epoch"] == lib["epoch"] and w["upper"] <= head,
                "RESYNC_REQUIRED",
                "同步窗口已失效",
            )
            rows = [
                dict(r)
                for r in c.execute(
                    select(changes)
                    .where(
                        changes.c.library_id == lib["id"],
                        changes.c.seq > previous["seq"],
                        changes.c.seq <= w["upper"],
                    )
                    .order_by(changes.c.seq)
                    .limit(limit + 1)
                ).mappings()
            ]
        more = len(rows) > limit
        rows = rows[:limit]
        seq = rows[-1]["seq"] if more else w["upper"]
        for r in rows:
            r["seq"] = str(r["seq"])
            r["revision"] = str(r["revision"])
            r.pop("created_at")
        return response(
            request,
            {
                "items": rows,
                "next_cursor": encode({"epoch": lib["epoch"], "seq": seq}),
                "window_token": encode(w),
                "has_more": more,
                "safe_watermark": str(w["upper"]),
            },
        )

    @app.get("/api/v1/sync/entities")
    def entities(request: Request, note_ids: str):
        ids = sorted(set(note_ids.split(",")))
        require(len(ids) <= 100, "INVALID_INPUT", "每批最多100篇", 422)
        out = []
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            for id in ids:
                try:
                    n = get(c, lid, id)
                    out.append({"id": id, "state": "active", "revision": str(n["revision"])})
                except Problem:
                    out.append({"id": id, "state": "deleted"})
        return response(request, {"items": out})

    @app.get("/api/v1/runtime/access")
    def access(request: Request):
        p = db.config.root / "runtime/lan-status.json"
        return response(request, json.loads(p.read_text()) if p.exists() else {"state": "disabled"})

    @app.post("/api/v1/runtime/lan")
    def lan(cmd: LAN, request: Request):
        require(app.state.management, "LOCAL_ONLY", "请在电脑本机入口操作", 403)

        def action(tx):
            atomic_json(
                db.config.root / "runtime/lan-command.json",
                {"action": cmd.action, "operation_id": cmd.operation_id},
            )
            return {"state": "requested", "operation_id": cmd.operation_id}

        return respond(request, transact(db, cmd, "POST /runtime/lan", action))
