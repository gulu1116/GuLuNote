from app.platform.processes import runtime_command, limited_run
from app.platform.files import durable_replace
from app.worker.registry import handlers
import hashlib
import os
from app.platform import locks
from pathlib import Path
from sqlalchemy import select, update, delete, or_
from app.core.errors import require
from app.core.types import uid, now
from app.modules.notes import service as notes
from app.modules.notes.document_parser import parse
from app.worker.queue import enqueue, publish
from .schema import uploads, assets, refs, links


def get_upload(tx, id):
    u = (
        tx.conn.execute(
            select(uploads).where(
                uploads.c.id == id, uploads.c.library_id == tx.lid, uploads.c.epoch == tx.epoch
            )
        )
        .mappings()
        .first()
    )
    require(u, "NOT_FOUND", "上传会话不存在", 404)
    notes.get(tx.conn, tx.lid, u["note_id"])
    return dict(u)


def video_allowed(tx, name, mime):
    extension = Path(name).suffix.lower()
    if mime.lower().startswith("video/") or extension in {
        ".mp4",
        ".webm",
        ".mkv",
        ".avi",
        ".mov",
        ".m4v",
        ".wmv",
        ".flv",
        ".mpeg",
        ".mpg",
        ".3gp",
    }:
        allowed = notes.setting(tx.conn, tx.lid, "video_extensions", [".mp4", ".webm"])
        require(
            not allowed or extension in {s.lower() for s in allowed},
            "VIDEO_FORMAT_DISABLED",
            "此视频格式未启用，可在文件与存储设置中调整",
            422,
        )


def create(tx, cmd):
    notes.get(tx.conn, tx.lid, cmd.note_id)
    if cmd.category == "attachment":
        video_allowed(tx, cmd.file_name, cmd.declared_mime)
        require(
            cmd.expected_bytes <= notes.setting(tx.conn, tx.lid, "attachment_max_bytes", 5242880),
            "ATTACHMENT_TOO_LARGE",
            "附件超过当前大小上限",
            413,
        )
    id, aid = uid(), uid()
    tx.conn.execute(
        uploads.insert().values(
            id=id,
            library_id=tx.lid,
            epoch=tx.epoch,
            note_id=cmd.note_id,
            category=cmd.category,
            original_name=cmd.file_name,
            declared_mime=cmd.declared_mime,
            expected_bytes=cmd.expected_bytes,
            state="created",
            reserved_asset_id=aid,
            final_key=aid + "/original",
        )
    )
    return {"upload_id": id}


def complete(db, tx, id):
    u = get_upload(tx, id)
    if u["state"] == "finalized":
        return {"asset_id": u["reserved_asset_id"], "state": "ready"}
    require(u["state"] == "received", "UPLOAD_NOT_READY", "上传尚未完整接收", 422)
    if u["category"] == "attachment":
        video_allowed(tx, u["original_name"], u["declared_mime"])
        require(
            u["received_bytes"] <= notes.setting(tx.conn, tx.lid, "attachment_max_bytes", 5242880),
            "ATTACHMENT_TOO_LARGE",
            "附件超过当前大小上限",
            413,
        )
    aid = u["reserved_asset_id"]
    dest = db.asset_root / u["final_key"]
    src = db.config.root / u["temp_key"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(db.config.root / "runtime" / ("asset-" + aid + ".lock"), "a") as lock:
        try:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            require(False, "ASSET_BUSY", "附件正在处理中，请重试", 409)
        # Stable ID and final key were committed when the upload was created.
        if dest.exists():
            require(
                hashlib.sha256(dest.read_bytes()).hexdigest() == u["sha256"],
                "FILE_CORRUPT",
                "文件完整性不符",
                422,
            )
        else:
            require(src.exists(), "UPLOAD_NOT_READY", "暂存文件缺失，请重新上传", 422)
            require(hashlib.sha256(src.read_bytes()).hexdigest() == u["sha256"],
                    "FILE_CORRUPT", "Check the staged file", 422)
            durable_replace(src, dest)
        tx.conn.execute(
            assets.insert().values(
                id=aid,
                library_id=tx.lid,
                owner_note_id=u["note_id"],
                upload_id=id,
                storage_key=u["final_key"],
                original_name=u["original_name"],
                mime=u["declared_mime"],
                bytes=u["received_bytes"],
                sha256=u["sha256"],
                state="ready",
                thumbnail_status="pending" if u["category"] == "image" else "unsupported",
                created_at=now(),
            )
        )
        tx.conn.execute(
            refs.insert().values(
                asset_id=aid,
                ref_kind="pending_insert" if u["category"] == "image" else "explicit",
                ref_owner_id=u["note_id"],
            )
        )
        tx.conn.execute(update(uploads).where(uploads.c.id == id).values(state="finalized"))
        if u["category"] == "image":
            enqueue(tx, "thumbnail", {"asset_id": aid}, "thumbnail:" + aid)
        tx.change("asset", aid, 1)
        tx.head["search_revision"] += 1
    return {"asset_id": aid, "state": "ready"}


def saved(tx, n):
    ns, ids, _ = parse(n["markdown"])
    for id in ids:
        a = (
            tx.conn.execute(select(assets).where(assets.c.id == id, assets.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(
            a and a["owner_note_id"] == n["id"] and a["state"] == "ready",
            "ASSET_NOT_READY",
            "图片或附件不属于当前笔记，或已不可用",
            422,
        )
    tx.conn.execute(
        delete(refs).where(refs.c.ref_kind == "current", refs.c.ref_owner_id == n["id"])
    )
    for id in ids:
        tx.conn.execute(refs.insert().values(asset_id=id, ref_kind="current", ref_owner_id=n["id"]))
        tx.conn.execute(
            delete(refs).where(refs.c.asset_id == id, refs.c.ref_kind == "pending_insert")
        )
    tx.conn.execute(delete(links).where(links.c.source_id == n["id"]))
    if ns:
        tx.conn.execute(
            links.insert(), [dict(source_id=n["id"], target_id=id, library_id=tx.lid) for id in ns]
        )


def version(tx, n, vid):
    tx.conn.execute(delete(refs).where(refs.c.ref_kind == "version", refs.c.ref_owner_id == vid))
    if n:
        for id in parse(n["markdown"])[1]:
            tx.conn.execute(refs.insert().values(asset_id=id, ref_kind="version", ref_owner_id=vid))


def deleted(tx, id):
    from app.modules.notes.schema import versions
    require(not tx.conn.scalar(select(assets.c.id).where(
        assets.c.library_id == tx.lid, assets.c.owner_note_id == id,
        assets.c.state.not_in(["ready","deleted"]))), "ASSET_IN_USE", "Check pending original cleanup")
    originals = dict(tx.conn.execute(select(assets.c.id, assets.c.sha256).where(
        assets.c.library_id == tx.lid, assets.c.owner_note_id == id, assets.c.state == "ready")).all())
    ids = list(originals)
    owned_versions = select(versions.c.id).where(
        versions.c.library_id == tx.lid, versions.c.note_id == id)
    known = or_(
        refs.c.ref_kind.in_(["current", "explicit"]) & (refs.c.ref_owner_id == id),
        (refs.c.ref_kind == "version") & refs.c.ref_owner_id.in_(owned_versions))
    require(not tx.conn.scalar(select(refs.c.asset_id).where(
        refs.c.asset_id.in_(ids), ~known
    )), "ASSET_IN_USE", "Resolve unknown references, pending drafts or exports before permanent deletion")
    tx.conn.execute(update(assets).where(assets.c.id.in_(ids)).values(state="delete_pending"))
    tx.conn.execute(delete(refs).where(refs.c.asset_id.in_(ids), refs.c.ref_kind != "export"))
    tx.conn.execute(delete(links).where(links.c.source_id == id))
    for aid in ids:
        if not tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1)):
            enqueue(tx, "asset_delete", {"asset_id": aid, "owner":id, "sha256":originals[aid]},
                    "asset_delete:" + aid)


def intact_original(root, asset):
    path = root / asset["storage_key"]
    try:
        if asset["storage_key"] != asset["id"] + "/original" or path.resolve() != path or not path.is_file():
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == asset["sha256"]
    except OSError:
        return False


def thumbnail(db, job):
    import subprocess

    aid = job["payload_json"]["asset_id"]
    with db.engine.connect() as c:
        a = c.execute(select(assets).where(assets.c.id == aid)).mappings().one()
    rebuilding = "sha256" in job["payload_json"]
    if rebuilding:
        require(
            a["state"] == "ready" and a["thumbnail_status"] == "pending"
            and a["sha256"] == job["payload_json"]["sha256"]
            and intact_original(db.asset_root, a),
            "ASSET_CHANGED", "Recheck the restored image",
        )
    tmp = db.config.root / "staging" / f"{aid}-{job['lease_token']}.png"
    status = "ready"
    # First launch on Windows can spend time loading/scanning the bundled
    # interpreter. Retry a helper startup failure, not a rejected image (exit 2).
    for attempt in range(2):
        tmp.unlink(missing_ok=True)
        try:
            result = limited_run(
                runtime_command("thumbnail", str(db.asset_root / a["storage_key"]), str(tmp)),
                timeout=30 if os.name == "nt" else 15,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if result.returncode == 0:
                break
            if result.returncode == 2:
                status = "unsupported"
                break
        except (subprocess.TimeoutExpired, OSError):
            pass
        if attempt == 1:
            if rebuilding:
                # 子进程未能正常启动时沿用队列的有限重试，解码拒绝仍按上方退出码处理。
                tmp.unlink(missing_ok=True)
                raise OSError("Thumbnail helper unavailable")
            status = "unsupported"

    def action(tx):
        current = tx.conn.execute(select(assets).where(assets.c.id == aid)).mappings().one()
        require(current["state"] == "ready", "ASSET_DELETED", "附件已删除", 410)
        notes.get(tx.conn, tx.lid, current["owner_note_id"])
        if status == "ready":
            os.replace(tmp, db.config.root / "thumbnails" / f"{aid}.png")
        tx.conn.execute(update(assets).where(assets.c.id == aid).values(thumbnail_status=status))
        return {"thumbnail_status": status}

    try:
        publish(db, job, action)
    finally:
        tmp.unlink(missing_ok=True)


def remove(db, job):
    aid = job["payload_json"]["asset_id"]

    def action(tx):
        a = tx.conn.execute(select(assets).where(assets.c.id == aid)).mappings().first()
        if not a:
            return {}
        require(a["state"] == "delete_pending" and a["library_id"] == tx.lid,
                "ASSET_IN_USE", "原件状态已变化")
        if tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1)):
            if job["payload_json"].get("review"):
                tx.conn.execute(update(assets).where(assets.c.id == aid).values(state="ready"))
                return {"deleted": False}
            require(False, "ASSET_IN_USE", "附件仍被引用")
        from app.modules.notes.schema import notes as nt
        from .protection import dependencies

        owner = tx.conn.scalar(select(nt.c.state).where(nt.c.id == a["owner_note_id"]))
        if owner in ("deleting", None):
            payload = job["payload_json"]
            require(payload.get("owner") == a["owner_note_id"] and payload.get("sha256") == a["sha256"]
                    and a["library_id"] == tx.lid, "ASSET_IN_USE", "Unknown deletion scope")
        else:
            protected, signature = dependencies(tx, a)
            if protected or signature != job["payload_json"].get("review"):
                tx.conn.execute(update(assets).where(assets.c.id == aid).values(state="ready"))
                return {"deleted": False}
        source = db.asset_root / a["storage_key"]
        if source.exists():
            with source.open("rb") as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == a["sha256"],
                        "FILE_CORRUPT", "Original changed after confirmation")
            source.unlink()
        (db.config.root / "thumbnails" / f"{aid}.png").unlink(missing_ok=True)
        from app.modules.ai.documents import cleanup_asset

        cleanup_asset(tx, aid)
        tx.conn.execute(update(assets).where(assets.c.id == aid).values(state="deleted"))
        return {"deleted": True}

    publish(db, job, action)


notes.save_hooks.append(saved)
notes.version_hooks.append(version)
notes.delete_hooks.append(deleted)

handlers.update(thumbnail=thumbnail, asset_delete=remove)
