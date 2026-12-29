from app.platform.processes import runtime_command, limited_run
from app.platform.files import durable_replace, file_sha256
import hashlib
import os
import tempfile
from app.platform import locks
from pathlib import Path
from sqlalchemy import select, update, delete, or_
from app.core.errors import Problem, require
from app.core.types import uid, now, uuid_v4
from app.modules.ai.withdrawal import invalidate
from app.modules import features
from app.modules.notes import service as notes
from app.infrastructure.edit import check
from app.modules.notes.document_parser import locations
from app.modules.notes.proofs import note_proof
from app.modules.notes.schema import notes as note_table, versions
from app.worker.jobs import publish
from .dependencies import dependencies
from .jobs import enqueue_assets, thumbnail_source
from .schema import uploads, assets, refs, links


def check_owner(conn, lid, asset):
    if asset["capture_id"]:
        from app.modules.captures.access import readable
        require(readable(conn, lid, asset["capture_id"]) and conn.scalar(select(refs.c.asset_id).where(
            refs.c.asset_id == asset["id"], refs.c.ref_kind == "capture",
            refs.c.ref_owner_id == asset["capture_id"])), "NOT_FOUND", "Capture unavailable", 404)
    else:
        notes.require_notes(conn, lid, asset["owner_note_id"])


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
        notes.require_notes(tx.conn, tx.lid, u["note_id"])
    return dict(u)


def check_attachment(tx, name, mime, size):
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
        allowed = features.setting(tx.conn, tx.library, "video_extensions")
        require(
            not allowed or extension in {s.lower() for s in allowed},
            "VIDEO_FORMAT_DISABLED",
            "此视频格式未启用，可在文件与存储设置中调整",
            422,
        )
    require(
        size <= features.setting(tx.conn, tx.library, "attachment_max_bytes"),
        "ATTACHMENT_TOO_LARGE",
        "附件超过当前大小上限",
        413,
    )


def require_id(value, label):
    try:
        uuid_v4(value or "")
    except ValueError:
        raise Problem("INVALID_INPUT", f"Invalid {label}", 422) from None


def create(db, tx, cmd):
    if cmd.writer_id is not None:
        owner = notes.get(tx.conn, tx.lid, cmd.note_id, body=False)
        current = note_proof(db, tx.conn, tx.library, owner)
        check(cmd, current, current["revision"])
        require(cmd.authorization_version == current["authorization_version"] and cmd.writer_id,
                "AUTHORIZATION_CHANGED", "请核对上传授权", 403)
    cid = cmd.capture_id
    require((cid is None) != (cmd.note_id is None), "INVALID_INPUT", "Choose one owner", 422)
    if cid is not None:
        from app.modules.captures import access
        from app.modules.captures.schema import captures
        access.permit(tx, "capture")
        require_id(cid, "capture ID")
        require(cmd.library_id == tx.lid and cmd.authorization_version == str(tx.head["authorization_version"]),
                "AUTHORIZATION_CHANGED", "Check capture permissions", 403)
        require(not tx.conn.scalar(select(captures.c.capture_id).where(captures.c.capture_id == cid)),
                "REVISION_CONFLICT", "Capture already exists")
    elif cmd.writer_id is None:
        notes.require_notes(tx.conn, tx.lid, cmd.note_id)
    if cmd.category == "attachment":
        check_attachment(tx, cmd.file_name, cmd.declared_mime, cmd.expected_bytes)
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
    result = {"upload_id": id}
    if cmd.writer_id is not None:
        result.update(writer_id=cmd.writer_id, authorization_version=cmd.authorization_version)
    return result


def complete(db, tx, u):
    id = u["id"]
    if u["state"] == "finalized":
        return {"asset_id": u["reserved_asset_id"], "state": "ready"}
    require(u["state"] == "received", "UPLOAD_NOT_READY", "上传尚未完整接收", 422)
    if u["category"] == "attachment":
        check_attachment(tx, u["original_name"], u["declared_mime"], u["received_bytes"])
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
            enqueue_assets(tx, "thumbnail", [{"asset_id": aid}])
        tx.change("asset", aid, 1)
        tx.head["search_revision"] += 1
    return {"asset_id": aid, "state": "ready"}


def add_refs(tx, kind, owner, ids):
    if ids:
        tx.conn.execute(refs.insert(), [
            dict(asset_id=id, ref_kind=kind, ref_owner_id=owner) for id in ids
        ])


def saved(tx, n, document):
    ids = document.asset_ids
    if ids:
        ready = tx.conn.scalars(select(assets.c.id).where(
            assets.c.id.in_(ids), assets.c.library_id == tx.lid,
            assets.c.owner_note_id == n["id"], assets.c.state == "ready"
        ))
        require(set(ready) == ids, "ASSET_NOT_READY", "图片或附件不属于当前笔记，或已不可用", 422)
    write_links(tx, n["id"], document)


def detach(tx, nid, aid, revision):
    owner = notes.get(tx.conn, tx.lid, nid, body=False)
    require(owner["revision"] == int(revision), "REVISION_CONFLICT", "笔记已变化")
    # The head lock protects this set until commit. A row with no references is still detachable.
    kinds = set(tx.conn.scalars(select(refs.c.ref_kind).distinct().select_from(
        assets.outerjoin(refs, assets.c.id == refs.c.asset_id)
    ).where(assets.c.id == aid, assets.c.owner_note_id == nid)))
    require(kinds, "NOT_FOUND", "附件不存在", 404)
    require("current" not in kinds, "ASSET_IN_USE", "请先从正文移除引用")
    require(kinds <= {None, "explicit"}, "ASSET_IN_USE", "Draft, upload, history or export still needs the file")
    tx.conn.execute(delete(refs).where(refs.c.asset_id == aid, refs.c.ref_kind == "explicit"))
    tx.change("asset", aid, 1, "detached")
    tx.head["search_revision"] += 1
    return {"detached": True, "history_retained": False}


def backlinks(conn, lid, target):
    notes.require_notes(conn, lid, target)
    # Preserve the link index order, regardless of the order of the streamed bodies.
    sources = dict.fromkeys(conn.scalars(select(links.c.source_id).where(
        links.c.target_id == target, links.c.library_id == lid
    )))
    for source in notes.visible_rows(conn, lid, sources, note_table):
        matches = locations(source.markdown, target)
        if matches:
            sources[source.id] = {
                **notes.public(source, False), "locations": matches,
                "count": sum(m["count"] for m in matches),
            }
    return [item for item in sources.values() if item is not None]


def write_links(tx, nid, document):
    """Replace links after ownership and readiness have been checked under the head lock."""
    ns, ids = document.note_ids, document.asset_ids
    tx.conn.execute(delete(refs).where(refs.c.ref_kind == "current", refs.c.ref_owner_id == nid))
    add_refs(tx, "current", nid, ids)
    if ids:
        tx.conn.execute(delete(refs).where(refs.c.asset_id.in_(ids), refs.c.ref_kind == "pending_insert"))
    tx.conn.execute(delete(links).where(links.c.source_id == nid))
    if ns:
        tx.conn.execute(
            links.insert(), [dict(source_id=nid, target_id=id, library_id=tx.lid) for id in ns]
        )


def version(tx, ids, vid):
    add_refs(tx, "version", vid, ids)


def deleted(tx, ids):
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
        enqueue_assets(tx, "asset_delete", (
            {"asset_id": row.id, "owner": nid, "sha256": row.sha256}
            for nid in ids for row in originals.get(nid, ())
        ))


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
        source = thumbnail_source(conn, job)
    staging = db.config.root / "staging"
    tmp = staging / f"{aid}-{job['lease_token']}.png"
    original = db.asset_root / source["storage_key"]

    def action(tx):
        # publish 已核当前代和租约。锁内只查归属、权限与刚验过的文件标识。
        require(
            tx.lid == job["library_id"] and thumbnail_source(tx.conn, job) == source,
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

        owner = tx.conn.scalar(select(note_table.c.state).where(note_table.c.id == a["owner_note_id"]))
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
        invalidate(tx, "pdf", [aid])
        tx.conn.execute(update(assets).where(assets.c.id == aid).values(state="deleted"))
        return {"deleted": True}

    publish(db, job, action)
