from typing import Literal
from pathlib import Path
import hashlib
import os
from fastapi import Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from pydantic import Field
from sqlalchemy import select, update, delete
from app.core.types import Command, Empty, Expected, uid, iso
from app.core.errors import require, Problem
from app.main import response, respond
from app.infrastructure.uow import transact, internal
from app.modules.notes import service as notes
from . import service
from .schema import uploads, assets, refs, links


class New(Command):
    note_id: str
    category: Literal["image", "attachment"]
    file_name: str = Field(min_length=1, max_length=255)
    declared_mime: str = Field(default="application/octet-stream", max_length=255)
    expected_bytes: int = Field(ge=0)


def register(app):
    from . import protection
    protection.register(app)
    db = app.state.db
    app.state.assets_ready = True

    @app.get("/api/v1/storage/usage")
    def storage_usage(request: Request):
        from .storage import usage

        return response(request, usage(db))

    @app.post("/api/v1/uploads")
    def create(cmd: New, request: Request):
        return respond(
            request, transact(db, cmd, "POST /uploads", lambda tx: service.create(tx, cmd))
        )

    @app.get("/api/v1/uploads/{id}")
    def status(id: str, request: Request, library_id: str, library_epoch: str, note_id: str):
        from app.infrastructure.uow import locked_tx
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            require(tx.lid == library_id and tx.epoch == library_epoch,
                    "LIBRARY_EPOCH_CHANGED", "Check the upload source")
            upload = service.get_upload(tx, id)
            require(upload["note_id"] == note_id, "NOT_FOUND", "Check the upload owner", 404)
            data = {k: upload[k] for k in ("state","received_bytes","sha256","expected_bytes","note_id")}
            if upload["state"] == "finalized":
                aid = conn.scalar(select(assets.c.id).where(
                    assets.c.id == upload["reserved_asset_id"], assets.c.library_id == tx.lid,
                    assets.c.owner_note_id == note_id, assets.c.state == "ready",
                    assets.c.sha256 == upload["sha256"]))
                require(aid, "ASSET_NOT_READY", "Check the original file")
                data["asset_id"] = aid
        return response(request, data)

    @app.put("/api/v1/uploads/{id}/body")
    async def body(id: str, request: Request):
        epoch = request.headers.get("x-library-epoch")
        token = uid()
        key = "staging/" + token

        def begin(tx):
            u = service.get_upload(tx, id)
            require(u["state"] in {"created", "failed"}, "UPLOAD_BUSY", "上传会话不可覆盖")
            tx.conn.execute(
                update(uploads)
                .where(uploads.c.id == id)
                .values(state="receiving", receive_token=token, temp_key=key)
            )
            return u

        u = await run_in_threadpool(internal, db, epoch, begin)
        size = 0
        h = hashlib.sha256()
        path = db.config.root / key
        try:
            with open(path, "xb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    require(
                        size <= u["expected_bytes"], "INVALID_INPUT", "实际大小超出声明大小", 413
                    )
                    await run_in_threadpool(f.write, chunk)
                    h.update(chunk)
                await run_in_threadpool(f.flush)
                await run_in_threadpool(os.fsync, f.fileno())
            require(size == u["expected_bytes"], "UPLOAD_INCOMPLETE", "接收大小不符", 422)

            def finish(tx):
                current = service.get_upload(tx, id)
                require(
                    current["state"] == "receiving" and current["receive_token"] == token,
                    "UPLOAD_CANCELLED",
                    "上传已取消或失效",
                )
                tx.conn.execute(
                    update(uploads)
                    .where(uploads.c.id == id)
                    .values(state="received", received_bytes=size, sha256=h.hexdigest())
                )
                return {"received_bytes": size, "sha256": h.hexdigest()}

            result = await run_in_threadpool(internal, db, epoch, finish)
        except Exception:

            def failed(tx):
                tx.conn.execute(
                    update(uploads)
                    .where(
                        uploads.c.id == id,
                        uploads.c.receive_token == token,
                        uploads.c.state == "receiving",
                    )
                    .values(state="failed")
                )

            try:
                await run_in_threadpool(internal, db, epoch, failed)
            finally:
                path.unlink(missing_ok=True)
            raise
        return response(request, result)

    @app.post("/api/v1/uploads/{id}/complete")
    def complete(id: str, cmd: Empty, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /uploads/" + id + "/complete",
                lambda tx: service.complete(db, tx, id),
                read_guard=lambda tx: service.get_upload(tx, id),
            ),
        )

    @app.post("/api/v1/uploads/{id}/cancel")
    def cancel(id: str, cmd: Empty, request: Request):
        def action(tx):
            u = service.get_upload(tx, id)
            if u["state"] != "finalized":
                tx.conn.execute(update(uploads).where(uploads.c.id == id).values(state="cancelled"))
            return {"state": "finalized" if u["state"] == "finalized" else "cancelled"}

        return respond(request, transact(db, cmd, "POST /uploads/" + id + "/cancel", action))

    @app.get("/api/v1/notes/{id}/assets")
    def listing(id: str, request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            notes.get(c, lid, id)
            rows = [
                dict(r)
                for r in c.execute(
                    select(assets).where(
                        assets.c.owner_note_id == id,
                        assets.c.state == "ready",
                        assets.c.id.in_(
                            select(refs.c.asset_id).where(
                                refs.c.ref_kind.in_(["explicit", "current", "pending_insert"])
                            )
                        ),
                    )
                ).mappings()
            ]
            for r in rows:
                r["created_at"] = iso(r["created_at"])
                r.pop("storage_key")
        return response(request, {"items": rows})

    def downloadable(id):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            a = (
                c.execute(select(assets).where(assets.c.id == id, assets.c.library_id == lid))
                .mappings()
                .first()
            )
            require(a and a["state"] == "ready", "ASSET_DELETED", "附件不可用", 410)
            notes.get(c, lid, a["owner_note_id"])
            return dict(a)

    @app.get("/api/v1/assets/{id}/download")
    def download(id: str):
        a = downloadable(id)
        return FileResponse(
            db.asset_root / a["storage_key"],
            filename=Path(a["original_name"]).name,
            media_type="application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/v1/assets/{id}/thumbnail")
    def thumbnail(id: str):
        a = downloadable(id)
        require(a["thumbnail_status"] == "ready", "PREVIEW_UNAVAILABLE", "缩略图不可用", 404)
        return FileResponse(db.config.root / "thumbnails" / f"{id}.png", media_type="image/png")

    @app.post("/api/v1/notes/{id}/assets/{aid}/detach")
    def detach(id: str, aid: str, cmd: Expected, request: Request):
        def action(tx):
            n = notes.get(tx.conn, tx.lid, id)
            require(n["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "笔记已变化")
            a = (
                tx.conn.execute(
                    select(assets).where(assets.c.id == aid, assets.c.owner_note_id == id)
                )
                .mappings()
                .first()
            )
            require(a, "NOT_FOUND", "附件不存在", 404)
            require(
                not tx.conn.scalar(
                    select(refs.c.asset_id).where(
                        refs.c.asset_id == aid, refs.c.ref_kind == "current"
                    )
                ),
                "ASSET_IN_USE",
                "请先从正文移除引用",
            )
            require(not tx.conn.scalar(select(refs.c.asset_id).where(
                refs.c.asset_id == aid, refs.c.ref_kind.in_(["draft","version","export","pending_insert"])
            )), "ASSET_IN_USE", "Draft, upload, history or export still needs the file")
            tx.conn.execute(
                delete(refs).where(
                    refs.c.asset_id == aid, refs.c.ref_kind.in_(["explicit", "pending_insert"])
                )
            )
            tx.change("asset", aid, 1, "detached")
            tx.head["search_revision"] += 1
            return {
                "detached": True,
                "history_retained": bool(
                    tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1))
                ),
            }

        return respond(request, transact(db, cmd, f"POST /notes/{id}/assets/{aid}/detach", action))

    @app.get("/api/v1/notes/{id}/backlinks")
    def backlinks(id: str, request: Request):
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            notes.get(c, lid, id)
            rows = []
            for nid in c.execute(
                select(links.c.source_id).where(links.c.target_id == id, links.c.library_id == lid)
            ).scalars():
                try:
                    from app.modules.notes.document_parser import locations
                    source = notes.get(c, lid, nid)
                    matches = locations(source["markdown"], id)
                    if matches:
                        rows.append({**notes.public(source, False), "locations":matches,
                                     "count":sum(m["count"] for m in matches)})
                except Problem as exc:
                    if exc.status in {404, 410}:
                        continue
                    raise
        return response(request, {"items": rows})
