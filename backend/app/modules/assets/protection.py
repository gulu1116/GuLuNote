"""清理原件独立于移除正文链接和解除附件关系。"""

from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid5
from fastapi import Request
from sqlalchemy import select, delete, update
from app.core.types import Command, uid, now, digest
from app.core.errors import require
from app.infrastructure.uow import transact
from app.main import respond, response
from app.modules.notes import service as notes
from app.modules.notes.schema import previews, versions
from app.modules.notes.document_parser import parse
from app.worker.queue import enqueue
from .schema import refs, assets


class Pin(Command):
    writer_id: str
    asset_ids: list[str]
    action: Literal["hold", "preview_release", "release"] | None = None
    device_id: str | None = None
    expected_revision: str | None = None
    preview_token: str | None = None


class Review(Command):
    asset_id: str


class Remove(Review):
    preview_token: str


def dependencies(tx, asset):
    aid = asset["id"]
    owner = asset["owner_note_id"]
    if asset.get("capture_id"):
        from .schema import uploads
        from app.modules.captures.access import readable

        if (not tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1))
                and tx.conn.scalar(select(uploads.c.id).where(
                    uploads.c.id == asset["upload_id"], uploads.c.library_id == tx.lid,
                    uploads.c.capture_id == asset["capture_id"], uploads.c.note_id.is_(None),
                    uploads.c.reserved_asset_id == aid, uploads.c.state == "cancelled",
                    uploads.c.sha256 == asset["sha256"], uploads.c.received_bytes == asset["bytes"]))):
            return [], digest(["released", aid, asset["upload_id"], asset["capture_id"], asset["sha256"]])
        reason = "capture" if readable(tx.conn, tx.lid, asset["capture_id"]) else "pending_or_trashed"
        return [reason], digest([aid, reason, asset["capture_id"]])
    n = notes.get(tx.conn, tx.lid, owner)
    reasons = set(tx.conn.scalars(select(refs.c.ref_kind).where(refs.c.asset_id == aid)))
    if aid in parse(n["markdown"]).asset_ids:
        reasons.add("current")
    for body in tx.conn.scalars(select(versions.c.markdown).where(versions.c.note_id == owner)):
        if aid in parse(body).asset_ids:
            reasons.add("version")
    return sorted(reasons), digest([owner, aid, asset["sha256"], n["revision"], sorted(reasons)])


def review(tx, cmd, confirm=False):
    asset = tx.conn.execute(select(assets).where(
        assets.c.id == cmd.asset_id, assets.c.library_id == tx.lid,
        assets.c.state == "ready")).mappings().first()
    require(asset, "NOT_FOUND", "File unavailable", 404)
    reasons, signature = dependencies(tx, asset)
    if not confirm:
        token = uid()
        tx.conn.execute(previews.insert().values(
            id=token, library_id=tx.lid, epoch=tx.epoch, target_type="original", target_id=cmd.asset_id,
            dependency_hash=signature, expires_at=now()+timedelta(minutes=5)))
        return dict(preview_token=token, protected=reasons, file_name=asset["original_name"],
                    sha256=asset["sha256"], bytes=asset["bytes"])
    require(not reasons and tx.conn.scalar(select(previews.c.id).where(
        previews.c.id == cmd.preview_token, previews.c.target_type == "original",
        previews.c.library_id == tx.lid, previews.c.epoch == tx.epoch,
        previews.c.target_id == cmd.asset_id, previews.c.expires_at > now(),
        previews.c.dependency_hash == signature)), "ASSET_IN_USE", "Review file dependencies")
    tx.conn.execute(update(assets).where(assets.c.id == cmd.asset_id).values(state="delete_pending"))
    job = enqueue(tx, "asset_delete", {"asset_id":cmd.asset_id,"review":signature},
                  "asset_delete:"+cmd.preview_token)
    tx.change("asset", cmd.asset_id, 0, "delete")
    return {"job_id":job}


def release(tx, nid, writer):
    tx.conn.execute(delete(refs).where(
        refs.c.ref_kind == "draft", refs.c.ref_owner_id == writer,
        refs.c.asset_id.in_(select(assets.c.id).where(
            assets.c.library_id == tx.lid, assets.c.owner_note_id == nid))))


def device_guard(db, tx, nid, cmd):
    """Persist a conservative owner scope until an explicit, scoped recheck."""
    from app.modules.notes.editing import detail
    from app.infrastructure.edit import check
    row = detail(db, tx.conn, tx.library, nid)
    check(cmd, row, cmd.expected_revision)
    require(cmd.library_id == tx.lid and cmd.authorization_version == row["authorization_version"],
            "EDIT_TOKEN_INVALID", "Reopen the original note")
    try:
        device = UUID(cmd.device_id or "")
        require(str(device) == cmd.device_id and device.version == 4,
                "INVALID_INPUT", "Invalid device", 422)
    except ValueError:
        require(False, "INVALID_INPUT", "Invalid device", 422)
    # v5 keeps owner-scope holds disjoint from legacy v4 writer-only pins.
    holder = str(uuid5(UUID(tx.epoch), ":".join((tx.lid, nid, cmd.device_id, cmd.writer_id))))
    files = tx.conn.execute(select(assets).where(
        assets.c.library_id == tx.lid, assets.c.owner_note_id == nid,
        assets.c.state.in_(["ready", "delete_pending"])).order_by(assets.c.id)).mappings().all()
    owned = {a["id"] for a in files}
    require(set(cmd.asset_ids) <= owned, "ASSET_NOT_READY", "Check file ownership")
    held = set(tx.conn.scalars(select(refs.c.asset_id).where(
        refs.c.asset_id.in_(owned), refs.c.ref_kind == "draft", refs.c.ref_owner_id == holder)))
    if cmd.action == "hold":
        if owned - held:
            tx.conn.execute(refs.insert(), [dict(asset_id=aid, ref_kind="draft", ref_owner_id=holder)
                                            for aid in sorted(owned - held)])
        return {"protected": len(owned)}
    require(not cmd.asset_ids and cmd.action in ("preview_release", "release"),
            "INVALID_INPUT", "Confirm the entire writer scope", 422)
    selected = [a for a in files if a["id"] in held]
    dependencies_before = sorted(tuple(r) for r in tx.conn.execute(select(refs).where(
        refs.c.asset_id.in_(held))))
    signature = digest([tx.lid, tx.epoch, nid, holder, row["edit_token"], dependencies_before,
                        [(a["id"], a["sha256"], a["state"]) for a in selected]])
    if cmd.action == "preview_release":
        token = uid()
        tx.conn.execute(previews.insert().values(
            id=token, library_id=tx.lid, epoch=tx.epoch, target_type="draft_release", target_id=nid,
            dependency_hash=signature, expires_at=now()+timedelta(minutes=5)))
        return {"preview_token": token, "files": [
            dict(id=a["id"], name=a["original_name"], sha256=a["sha256"], bytes=a["bytes"],
                 protected=dependencies(tx,a)[0]) for a in selected]}
    preview = tx.conn.execute(delete(previews).where(
        previews.c.id == cmd.preview_token, previews.c.target_type == "draft_release",
        previews.c.library_id == tx.lid, previews.c.epoch == tx.epoch,
        previews.c.target_id == nid, previews.c.expires_at > now(),
        previews.c.dependency_hash == signature))
    require(preview.rowcount == 1, "PREVIEW_CHANGED", "Recheck the draft impact")
    release(tx, nid, holder)
    return {"released": len(selected), "files": [
        dict(id=a["id"], protected=dependencies(tx, a)[0]) for a in selected]}


def register(app):
    db = app.state.db

    @app.put("/api/v1/notes/{id}/draft-assets")
    def draft_assets(id: str, cmd: Pin, request: Request):
        def action(tx):
            try:
                require(str(UUID(cmd.writer_id)) == cmd.writer_id and UUID(cmd.writer_id).version == 4,
                        "INVALID_INPUT", "Invalid writer", 422)
            except ValueError:
                require(False, "INVALID_INPUT", "Invalid writer", 422)
            if cmd.action:
                if cmd.action != "hold":
                    require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
                return device_guard(db, tx, id, cmd)
            require(not cmd.device_id, "INVALID_INPUT", "Specify device action", 422)
            notes.get(tx.conn, tx.lid, id)
            ids = set(cmd.asset_ids)
            found = set(tx.conn.scalars(select(assets.c.id).where(
                assets.c.id.in_(ids), assets.c.owner_note_id == id, assets.c.library_id == tx.lid,
                assets.c.state == "ready")))
            require(ids == found, "ASSET_NOT_READY", "Check file ownership")
            release(tx, id, cmd.writer_id)
            if ids:
                tx.conn.execute(refs.insert(), [dict(asset_id=aid,ref_kind="draft",
                    ref_owner_id=cmd.writer_id) for aid in ids])
            return {"protected":len(ids)}

        return respond(request, transact(db, cmd, f"PUT /notes/{id}/draft-assets", action))

    @app.get("/api/v1/deletion-previews/originals/{id}")
    def candidates(id: str, request: Request):
        require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            notes.get(conn, lid, id)
            rows = conn.execute(select(assets.c.id, assets.c.original_name).where(
                assets.c.library_id == lid, assets.c.owner_note_id == id, assets.c.state == "ready",
                assets.c.id.not_in(select(refs.c.asset_id)))).mappings().all()
        return response(request, {"items":[dict(r) for r in rows]})

    @app.post("/api/v1/deletion-previews/originals")
    def preview(cmd: Review, request: Request):
        return respond(request, transact(db,cmd,"POST /deletion-previews/originals",lambda tx: review(tx,cmd)))

    @app.post("/api/v1/deletions/originals")
    def remove(cmd: Remove, request: Request):
        return respond(request, transact(db,cmd,"POST /deletions/originals",lambda tx: review(tx,cmd,True)))
