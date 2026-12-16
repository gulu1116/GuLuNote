"""清理原件独立于移除正文链接和解除附件关系。"""

from datetime import timedelta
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


class Review(Command):
    asset_id: str


class Remove(Review):
    preview_token: str


def dependencies(tx, asset):
    aid = asset["id"]
    owner = asset["owner_note_id"]
    n = notes.get(tx.conn, tx.lid, owner)
    reasons = set(tx.conn.scalars(select(refs.c.ref_kind).where(refs.c.asset_id == aid)))
    if aid in parse(n["markdown"])[1]:
        reasons.add("current")
    for body in tx.conn.scalars(select(versions.c.markdown).where(versions.c.note_id == owner)):
        if aid in parse(body)[1]:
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
                  "asset_delete:"+cmd.asset_id)
    tx.change("asset", cmd.asset_id, 0, "delete")
    return {"job_id":job}


def release(tx, nid, writer):
    tx.conn.execute(delete(refs).where(
        refs.c.ref_kind == "draft", refs.c.ref_owner_id == writer,
        refs.c.asset_id.in_(select(assets.c.id).where(
            assets.c.library_id == tx.lid, assets.c.owner_note_id == nid))))


def register(app):
    db = app.state.db

    @app.put("/api/v1/notes/{id}/draft-assets")
    def draft_assets(id: str, cmd: Pin, request: Request):
        def action(tx):
            from uuid import UUID
            try:
                require(str(UUID(cmd.writer_id)) == cmd.writer_id and UUID(cmd.writer_id).version == 4,
                        "INVALID_INPUT", "Invalid writer", 422)
            except ValueError:
                require(False, "INVALID_INPUT", "Invalid writer", 422)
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
