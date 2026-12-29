from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
import hashlib
import os
import tempfile

import anyio
from fastapi import Depends, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from pydantic import Field
from sqlalchemy import select, update, delete
from app.core.types import Command, Empty, Expected, uid, iso
from app.core.errors import require, Problem
from app.main import response, respond
from app.infrastructure.uow import transact, internal, lookup
from app.modules.notes import service as notes
from . import service
from .schema import uploads, assets, refs, links


class _DownloadResponse(FileResponse):
    """沿用 FileResponse 的范围解析和分块发送，只读请求持有的已验副本。"""

    def __init__(self, snapshot, info, filename):
        super().__init__(
            "", stat_result=info, filename=filename, media_type="application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
        )
        self.snapshot = snapshot

    @asynccontextmanager
    async def _open_file(self):
        yield anyio.wrap_file(self.snapshot)

    async def __call__(self, scope, receive, send):
        # 不能把路径交给服务器重新打开。完整响应和 Range 都走同一文件句柄。
        extensions = dict(scope.get("extensions", {}))
        extensions.pop("http.response.pathsend", None)
        await super().__call__(dict(scope, extensions=extensions), receive, send)


class _BoundedCopy:
    def __init__(self, snapshot, limit):
        self.snapshot = snapshot
        self.limit = limit

    def write(self, chunk):
        # 即使原件在读取时增长，暂存也不超过登记大小。
        if self.snapshot.tell() + len(chunk) > self.limit:
            raise OSError("Original exceeds registered size")
        if self.snapshot.write(chunk) != len(chunk):
            raise OSError("Incomplete snapshot")


def _copy_download(root, asset, snapshot):
    try:
        stamp = service._verify_original(root, asset, _BoundedCopy(snapshot, asset["bytes"]))
    except Problem as exc:
        if exc.code != "ASSET_CHANGED":
            raise
        raise OSError("Original unavailable") from None
    info = service._original_stat(root / asset["storage_key"])
    if service._file_stamp(info) != stamp or snapshot.tell() != asset["bytes"]:
        raise OSError("Original changed")
    snapshot.seek(0)
    return info


class Cancel(Command):
    capture_id: str | None = None
    note_id: str | None = None
    asset_id: str | None = None
    sha256: str | None = None
    writer_id: str | None = None
    upload_operation_id: str | None = None


class New(Command):
    writer_id: str | None = None
    note_id: str | None = None
    capture_id: str | None = None
    category: Literal["image", "attachment"]
    file_name: str = Field(min_length=1, max_length=255)
    declared_mime: str = Field(default="application/octet-stream", max_length=255)
    expected_bytes: int = Field(ge=0)


def release_capture(tx, upload, cmd):
    source = lookup(tx, cmd.upload_operation_id)
    require(source and source["route"] == "POST /uploads" and
            source["response_json"].get("upload_id") == upload["id"]
            and cmd.library_id == tx.lid and cmd.authorization_version == str(upload["capture_authorization"])
            and upload["state"] == "finalized" and upload["capture_id"] == cmd.capture_id
            and upload["note_id"] is None and upload["reserved_asset_id"] == cmd.asset_id
            and upload["sha256"] == cmd.sha256 and upload["expected_bytes"] == upload["received_bytes"],
            "ASSET_IN_USE", "请核对速记和原上传回执")
    require(tx.conn.scalar(select(assets.c.id).where(
        assets.c.id == cmd.asset_id, assets.c.library_id == tx.lid,
        assets.c.upload_id == upload["id"], assets.c.owner_note_id.is_(None),
        assets.c.capture_id == cmd.capture_id, assets.c.bytes == upload["received_bytes"],
        assets.c.sha256 == cmd.sha256, assets.c.state == "ready")),
        "ASSET_IN_USE", "无法核对速记原件")
    held = tx.conn.execute(select(refs.c.ref_kind, refs.c.ref_owner_id).where(
        refs.c.asset_id == cmd.asset_id)).all()
    require(held == [("pending_insert", cmd.capture_id)], "ASSET_IN_USE", "原件已引用或暂存关系已变化")
    tx.conn.execute(delete(refs).where(refs.c.asset_id == cmd.asset_id,
        refs.c.ref_kind == "pending_insert", refs.c.ref_owner_id == cmd.capture_id))
    # 仅解除暂存保护，磁盘原件仍须经过预览、确认和清理任务的再次核对。
    tx.conn.execute(update(uploads).where(uploads.c.id == upload["id"]).values(state="cancelled"))
    tx.change("asset", cmd.asset_id, 1, "detached")
    return {"state": "finalized", "released": True, "asset_id": cmd.asset_id}


def release_pending(tx, upload, cmd):
    source = lookup(tx, cmd.upload_operation_id)
    require(source and source["route"] == "POST /uploads", "ASSET_IN_USE", "缺少原上传回执")
    proof = source["response_json"]
    require(cmd.library_id == tx.lid and cmd.authorization_version == str(tx.head["authorization_version"])
            and proof.get("authorization_version") == cmd.authorization_version
            and proof.get("writer_id") == cmd.writer_id and proof.get("upload_id") == upload["id"]
            and upload["state"] == "finalized" and upload["category"] == "image"
            and upload["note_id"] == cmd.note_id and upload["reserved_asset_id"] == cmd.asset_id
            and upload["sha256"] == cmd.sha256,
            "ASSET_IN_USE", "请核对原上传及写入者")
    require(tx.conn.scalar(select(assets.c.id).where(
        assets.c.id == cmd.asset_id, assets.c.library_id == tx.lid,
        assets.c.upload_id == upload["id"], assets.c.owner_note_id == cmd.note_id,
        assets.c.sha256 == cmd.sha256, assets.c.state == "ready")),
        "ASSET_IN_USE", "无法核对原件")
    released = tx.conn.execute(delete(refs).where(
        refs.c.asset_id == cmd.asset_id, refs.c.ref_kind == "pending_insert",
        refs.c.ref_owner_id == cmd.note_id)).rowcount
    if released:
        tx.change("asset", cmd.asset_id, 1, "detached")
        tx.head["search_revision"] += 1
    return {"state": "finalized", "released": bool(released), "asset_id": cmd.asset_id}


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
        def action(tx):
            if cmd.writer_id is not None:
                from app.infrastructure.edit import note_proof, check
                current = note_proof(db, tx.conn, tx.library, notes.get(tx.conn, tx.lid, cmd.note_id))
                check(cmd, current, current["revision"])
                require(cmd.authorization_version == current["authorization_version"] and cmd.writer_id,
                        "AUTHORIZATION_CHANGED", "请核对上传授权", 403)
            result = service.create(tx, cmd)
            if cmd.writer_id is not None:
                result.update(writer_id=cmd.writer_id, authorization_version=cmd.authorization_version)
            return result

        return respond(request, transact(db, cmd, "POST /uploads", action))

    @app.get("/api/v1/uploads/{id}")
    def status(id: str, request: Request, library_id: str, library_epoch: str, note_id: str | None = None, capture_id: str | None = None):
        from app.infrastructure.uow import locked_tx
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            require(tx.lid == library_id and tx.epoch == library_epoch,
                    "LIBRARY_EPOCH_CHANGED", "Check the upload source")
            upload = service.get_upload(tx, id)
            require(upload["note_id"] == note_id and upload["capture_id"] == capture_id, "NOT_FOUND", "Check the upload owner", 404)
            data = {k: upload[k] for k in ("state","received_bytes","sha256","expected_bytes","note_id")}
            if capture_id:
                data["capture_id"] = capture_id
            if upload["state"] == "finalized":
                aid = conn.scalar(select(assets.c.id).where(
                    assets.c.id == upload["reserved_asset_id"], assets.c.library_id == tx.lid,
                    assets.c.owner_note_id == note_id, assets.c.capture_id == capture_id, assets.c.state == "ready",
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
    def cancel(id: str, cmd: Cancel, request: Request):
        def action(tx):
            u = service.get_upload(tx, id)
            if cmd.capture_id is not None:
                require(cmd.writer_id is None and cmd.note_id is None and cmd.capture_id
                        and cmd.asset_id and cmd.sha256 and cmd.upload_operation_id,
                        "INVALID_INPUT", "请提供完整的速记原上传信息", 422)
                return release_capture(tx, u, cmd)
            proof = (cmd.note_id, cmd.asset_id, cmd.sha256, cmd.writer_id, cmd.upload_operation_id)
            if any(x is not None for x in proof):
                require(all(proof), "INVALID_INPUT", "请提供完整的原上传信息", 422)
                return release_pending(tx, u, cmd)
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
            service.check_owner(c, lid, a)
            return dict(a)

    def verified_download(id: str):
        a = downloadable(id)
        # 请求级依赖在传输结束或中止后关闭副本。复制与发送期间不持有数据库连接。
        with tempfile.TemporaryFile(dir=db.config.root / "staging") as snapshot:
            try:
                info = _copy_download(db.asset_root, a, snapshot)
            finally:
                # 核验失败时也先复核可见性，失权后不返回原件的存储状态。
                db.gate.check()
                current = downloadable(id)
                fields = ("library_id", "owner_note_id", "capture_id", "storage_key", "bytes", "sha256", "original_name")
                require(all(current[k] == a[k] for k in fields), "ASSET_DELETED", "附件不可用", 410)
            yield _DownloadResponse(snapshot, info, Path(a["original_name"]).name)

    @app.get("/api/v1/assets/{id}")
    def asset_info(id: str, request: Request):
        # 跨笔记粘贴时，来源笔记未必在本页缓存中。沿用下载时的可见性检查。
        a = downloadable(id)
        return response(request, {
            key: a[key] for key in ("id", "owner_note_id", "original_name", "mime")
        })

    @app.get("/api/v1/assets/{id}/download")
    def download(result=Depends(verified_download, scope="request")):
        return result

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
                refs.c.asset_id == aid, refs.c.ref_kind != "explicit"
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
