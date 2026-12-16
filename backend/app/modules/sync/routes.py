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
import os
from pathlib import Path


class LAN(Command):
    action: Literal["enable", "disable"]


class DesktopAction(Command):
    action: Literal["open_backup", "open_restore", "open_connection", "open_diagnostics"]


def register(app):
    from .catalog import register as register_catalog
    db = app.state.db
    secret = (db.config.root / "secrets/session.key").read_bytes()

    if app.state.management and os.getenv("GULUNOTE_DESKTOP_ROOT"):
        @app.post("/api/v1/runtime/desktop-action")
        def desktop_action(cmd: DesktopAction, request: Request):
            def action(tx):
                root = Path(os.environ["GULUNOTE_DESKTOP_ROOT"]) / "runtime"
                atomic_json(root / ("request-" + str(cmd.operation_id) + ".json"), {"action": cmd.action, "reply": False})
                return {"state": "requested"}

            return respond(request, transact(db, cmd, "POST /runtime/desktop-action", action))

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

    register_catalog(app, encode)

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
            require("seq" in previous and "epoch" in previous, "INVALID_CURSOR", "同步游标无效", 422)
            require(previous["epoch"] == lib["epoch"], "LIBRARY_EPOCH_CHANGED", "旧同步游标已隔离")
            w = decode(window_token) if window_token else {"epoch": lib["epoch"], "upper": head}
            require(
                w.get("epoch") == lib["epoch"] and previous["seq"] <= w.get("upper", -1) <= head,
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

    @app.get("/api/v1/sync/note-bundles")
    def bundles(request: Request, note_ids: str, include_versions: bool = True):
        """Bounded bulk fetch for the existing frontend's library data model."""
        from app.modules.notes.schema import notes, versions
        from app.infrastructure.edit import note_proof
        from app.modules.notes.service import public
        from app.modules.assets.schema import assets, refs
        from app.modules.catalog.schema import folders, tags, note_tags, closure
        from app.core.types import iso

        ids = sorted(set(note_ids.split(",")))
        require(1 <= len(ids) <= 50, "INVALID_INPUT", "每批最多50篇", 422)
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            with c.begin():
                library = db.identity(c)
                lid = library["id"]
                rows = [
                    public(r)
                    for r in c.execute(
                        select(notes, folders.c.section_id)
                        .join(folders, folders.c.id == notes.c.folder_id)
                        .where(
                            notes.c.id.in_(ids),
                            notes.c.library_id == lid,
                            notes.c.state == "active",
                            folders.c.state == "active",
                            notes.c.folder_id.not_in(select(closure.c.descendant_id).join(
                                folders, folders.c.id == closure.c.ancestor_id
                            ).where(folders.c.state != "active")),

                        )
                    ).mappings()
                ]
                visible = [n["id"] for n in rows]
                names = {}
                tag_ids = {}
                for nid, tid, name in c.execute(
                    select(note_tags.c.note_id, tags.c.id, tags.c.name)
                    .join(tags, tags.c.id == note_tags.c.tag_id)
                    .where(note_tags.c.note_id.in_(visible))
                ):
                    names.setdefault(nid, []).append(name)
                    tag_ids.setdefault(nid, []).append(tid)
                tree = str(c.scalar(select(heads.c.tree_revision).where(heads.c.library_id == lid)))
                for n in rows:
                    n["tags"] = names.get(n["id"], [])
                    n["tag_ids"] = tag_ids.get(n["id"], [])
                    n["tree_revision"] = tree
                    n.update(note_proof(db, c, library, n))
                vv = [] if not include_versions else [
                    dict(v)
                    for v in c.execute(
                        select(versions).where(
                            versions.c.note_id.in_(visible), versions.c.library_id == lid
                        )
                    ).mappings()
                ]
                aa = [
                    dict(a)
                    for a in c.execute(
                        select(assets).where(
                            assets.c.owner_note_id.in_(visible),
                            assets.c.library_id == lid,
                            assets.c.state == "ready",
                            assets.c.id.in_(
                                select(refs.c.asset_id).where(
                                    refs.c.ref_kind.in_(["explicit", "current", "pending_insert"])
                                )
                            ),
                        )
                    ).mappings()
                ]
                for v in vv:
                    v["created_at"] = iso(v["created_at"])
                for a in aa:
                    a["created_at"] = iso(a["created_at"])
                    a.pop("storage_key")
        return response(request, {"notes": rows, "versions": vv, "assets": aa})

    @app.get("/api/v1/runtime/access")
    def access(request: Request):
        from app.platform.lan import access_status
        return response(request, access_status(db.config.root))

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
