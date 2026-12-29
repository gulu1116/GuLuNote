from app.platform.processes import runtime_command, limited_run
from app.platform.files import durable_replace, file_sha256
from app.worker.registry import handlers
import hashlib
import os
import tempfile
from app.platform import locks
from pathlib import Path
from sqlalchemy import select, update, delete, or_
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.infrastructure.schema import heads, jobs
from app.modules.notes import service as notes
from app.worker.queue import enqueue, publish
from .schema import uploads, assets, refs, links


def check_owner(conn, lid, asset):
    if asset["capture_id"]:
        from app.modules.captures.access import readable
        require(readable(conn, lid, asset["capture_id"]) and conn.scalar(select(refs.c.asset_id).where(
            refs.c.asset_id == asset["id"], refs.c.ref_kind == "capture",
            refs.c.ref_owner_id == asset["capture_id"])), "NOT_FOUND", "Capture unavailable", 404)
    else:
        notes.get(conn, lid, asset["owner_note_id"])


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
    if u["capture_id"]:
        from app.modules.captures.access import permit
        from app.modules.captures.schema import captures

        permit(tx, "capture")
        require(not tx.conn.scalar(select(captures.c.capture_id).where(
            captures.c.library_id == tx.lid, captures.c.capture_id == u["capture_id"],
            captures.c.trashed_at.is_not(None))), "NOT_FOUND", "Capture unavailable", 404)
        require(u["capture_authorization"] == tx.head["authorization_version"],
                "AUTHORIZATION_CHANGED", "Check capture permissions", 403)
    else:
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
    cid = getattr(cmd, "capture_id", None)
    require((cid is None) != (cmd.note_id is None), "INVALID_INPUT", "Choose one owner", 422)
    if cid is not None:
        from app.modules.captures import access, models
        from app.modules.captures.schema import captures
        access.permit(tx, "capture")
        try:
            models.uuid4(cid)
        except ValueError:
            require(False, "INVALID_INPUT", "Invalid capture ID", 422)
        require(cmd.library_id == tx.lid and cmd.authorization_version == str(tx.head["authorization_version"]),
                "AUTHORIZATION_CHANGED", "Check capture permissions", 403)
        require(not tx.conn.scalar(select(captures.c.capture_id).where(captures.c.capture_id == cid)),
                "REVISION_CONFLICT", "Capture already exists")
    else:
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
            capture_id=cid,
            capture_authorization=tx.head["authorization_version"] if cid else None,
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
                file_sha256(dest) == u["sha256"],
                "FILE_CORRUPT",
                "文件完整性不符",
                422,
            )
        else:
            require(src.exists(), "UPLOAD_NOT_READY", "暂存文件缺失，请重新上传", 422)
            require(file_sha256(src) == u["sha256"],
                    "FILE_CORRUPT", "Check the staged file", 422)
            durable_replace(src, dest)
        tx.conn.execute(
            assets.insert().values(
                id=aid,
                library_id=tx.lid,
                owner_note_id=u["note_id"], capture_id=u["capture_id"],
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
                ref_kind="pending_insert" if u["capture_id"] or u["category"] == "image" else "explicit",
                ref_owner_id=u["capture_id"] or u["note_id"],
            )
        )
        tx.conn.execute(update(uploads).where(uploads.c.id == id).values(state="finalized"))
        if u["category"] == "image" and not u["capture_id"]:
            enqueue(tx, "thumbnail", {"asset_id": aid}, "thumbnail:" + aid)
        tx.change("asset", aid, 1)
        tx.head["search_revision"] += 1
    return {"asset_id": aid, "state": "ready"}


def replace_refs(tx, kind, owner, ids):
    tx.conn.execute(delete(refs).where(refs.c.ref_kind == kind, refs.c.ref_owner_id == owner))
    if ids:
        tx.conn.execute(refs.insert(), [
            dict(asset_id=id, ref_kind=kind, ref_owner_id=owner) for id in ids
        ])


def saved(tx, n, document):
    ns, ids = document.note_ids, document.asset_ids
    if ids:
        ready = tx.conn.scalars(select(assets.c.id).where(
            assets.c.id.in_(ids), assets.c.library_id == tx.lid,
            assets.c.owner_note_id == n["id"], assets.c.state == "ready"
        ))
        require(set(ready) == ids, "ASSET_NOT_READY", "图片或附件不属于当前笔记，或已不可用", 422)
    replace_refs(tx, "current", n["id"], ids)
    if ids:
        tx.conn.execute(delete(refs).where(refs.c.asset_id.in_(ids), refs.c.ref_kind == "pending_insert"))
    tx.conn.execute(delete(links).where(links.c.source_id == n["id"]))
    if ns:
        tx.conn.execute(
            links.insert(), [dict(source_id=n["id"], target_id=id, library_id=tx.lid) for id in ns]
        )


def version(tx, ids, vid):
    replace_refs(tx, "version", vid, ids)


def deleted(tx, ids):
    from app.modules.notes.schema import versions

    originals, busy = {}, set()
    for row in tx.conn.execute(select(
        assets.c.id, assets.c.owner_note_id, assets.c.sha256, assets.c.state
    ).where(assets.c.library_id == tx.lid, assets.c.owner_note_id.in_(ids), assets.c.state != "deleted")):
        if row.state == "ready":
            originals.setdefault(row.owner_note_id, []).append(row)
        else:
            busy.add(row.owner_note_id)
    ready = [row.id for rows in originals.values() for row in rows]
    # A reference to a different member of the same batch is still a foreign reference.
    owned_versions = select(versions.c.id).where(
        versions.c.library_id == tx.lid, versions.c.note_id == assets.c.owner_note_id)
    known = or_(
        refs.c.ref_kind.in_(["current", "explicit"]) & (refs.c.ref_owner_id == assets.c.owner_note_id),
        (refs.c.ref_kind == "version") & refs.c.ref_owner_id.in_(owned_versions))
    blocked = set(tx.conn.scalars(select(assets.c.owner_note_id)
                  .join(refs, refs.c.asset_id == assets.c.id)
                  .where(assets.c.id.in_(ready), ~known))) if ready else set()
    for nid in ids:
        require(nid not in busy, "ASSET_IN_USE", "Check pending original cleanup")
        require(nid not in blocked, "ASSET_IN_USE",
                "Resolve unknown references, pending drafts or exports before permanent deletion")
    tx.conn.execute(delete(links).where(links.c.source_id.in_(ids)))
    if ready:
        tx.conn.execute(update(assets).where(assets.c.id.in_(ready)).values(state="delete_pending"))
        tx.conn.execute(delete(refs).where(refs.c.asset_id.in_(ready), refs.c.ref_kind != "export"))
        for nid in ids:
            for row in originals.get(nid, ()):
                enqueue(tx, "asset_delete", {"asset_id": row.id, "owner": nid, "sha256": row.sha256},
                        "asset_delete:" + row.id)


def _file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _original_stat(path: Path):
    # Windows Python 3.12 的 stat 和 fstat 对 ctime 含义不同。
    # 重新打开当前路径，既核对是否换件，也与读原件时的句柄使用同一时间来源。
    if os.name == "nt":
        with path.open("rb") as current:
            return os.fstat(current.fileno())
    return path.stat()


def _verify_original(root, asset, snapshot=None):
    path = root / asset["storage_key"]
    require(
        asset["storage_key"] == asset["id"] + "/original"
        and path.resolve() == path and path.is_file(),
        "ASSET_CHANGED", "Check the original path",
    )
    # 复制和摘要使用同一批字节。原件在核验中发生变化时，不发布本次结果。
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            asset.get("bytes", info.st_size) == info.st_size,
            "ASSET_CHANGED", "Original size changed",
        )
        stamp = _file_stamp(info)
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            if snapshot is not None:
                snapshot.write(chunk)
        require(
            digest.hexdigest() == asset["sha256"] and _file_stamp(os.fstat(stream.fileno())) == stamp,
            "ASSET_CHANGED", "Recheck the original image",
        )
    return stamp


def intact_original(root, asset):
    try:
        _verify_original(root, asset)
        return True
    except (OSError, Problem):
        return False


def _thumbnail_source(conn, job):
    payload = job["payload_json"]
    aid = payload["asset_id"]
    row = conn.execute(
        select(
            assets.c.id, assets.c.owner_note_id, assets.c.capture_id, assets.c.storage_key,
            assets.c.sha256, assets.c.bytes, heads.c.authorization_version, jobs.c.payload_json,
        )
        .join(heads, heads.c.library_id == assets.c.library_id)
        .join(jobs, jobs.c.library_id == assets.c.library_id)
        .where(
            assets.c.id == aid, assets.c.library_id == job["library_id"],
            assets.c.state == "ready", assets.c.thumbnail_status == "pending",
            jobs.c.id == job["id"], jobs.c.epoch == job["epoch"], jobs.c.type == "thumbnail",
            jobs.c.dedupe_key == "thumbnail:" + aid,
        )
    ).mappings().one_or_none()
    require(
        row and row["payload_json"] == payload
        and payload.get("sha256", row["sha256"]) == row["sha256"],
        "ASSET_CHANGED", "Recheck the image and thumbnail job",
    )
    return row


def _decode_thumbnail(snapshot, tmp, rebuilding):
    import subprocess

    # Windows 冷启动超时可再试一次，解码拒绝（退出码 2）无需重试。
    for _ in range(2):
        tmp.unlink(missing_ok=True)
        snapshot.seek(0)
        try:
            result = limited_run(
                runtime_command("thumbnail", "-", str(tmp)),
                stdin=snapshot,
                timeout=30 if os.name == "nt" else 15,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if result.returncode == 0:
                return "ready"
            if result.returncode == 2:
                return "unsupported"
        except (subprocess.TimeoutExpired, OSError):
            continue
    if rebuilding:
        raise OSError("Thumbnail helper unavailable")
    return "unsupported"


def thumbnail(db, job):
    aid = job["payload_json"]["asset_id"]
    with db.engine.connect() as conn:
        source = _thumbnail_source(conn, job)
    staging = db.config.root / "staging"
    tmp = staging / f"{aid}-{job['lease_token']}.png"
    original = db.asset_root / source["storage_key"]

    def action(tx):
        # publish 已核当前代和租约。锁内只查归属、权限与刚验过的文件标识。
        require(
            tx.lid == job["library_id"] and _thumbnail_source(tx.conn, job) == source,
            "ASSET_CHANGED", "Recheck the image and permissions",
        )
        check_owner(tx.conn, tx.lid, source)
        require(
            original.resolve() == original and _file_stamp(_original_stat(original)) == stamp,
            "ASSET_CHANGED", "Original changed before publication",
        )
        if status == "ready":
            os.replace(tmp, db.config.root / "thumbnails" / f"{aid}.png")
        tx.conn.execute(update(assets).where(assets.c.id == aid).values(thumbnail_status=status))
        return {"thumbnail_status": status}

    try:
        with tempfile.TemporaryFile(dir=staging) as snapshot:
            _verify_original(db.asset_root, source, snapshot)
            status = _decode_thumbnail(snapshot, tmp, "sha256" in job["payload_json"])
        stamp = _verify_original(db.asset_root, source)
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
        if not a["capture_id"] and owner in ("deleting", None):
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
            require(file_sha256(source) == a["sha256"],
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
