"""清理原件独立于移除正文链接和解除附件关系。"""

from typing import Literal
from uuid import UUID, uuid5
from fastapi import Request
from sqlalchemy import select, delete, update
from app.core.types import Command, digest
from app.core.errors import require
from app.http import response, write_command
from app.modules.notes import service as notes
from app.modules.notes.previews import issue, matches
from app.modules.notes.proofs import note_proof
from app.infrastructure.edit import check
from .dependencies import dependencies, protections
from app.worker.jobs import enqueue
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


def review(tx, cmd, confirm=False):
    asset = tx.conn.execute(select(assets).where(
        assets.c.id == cmd.asset_id, assets.c.library_id == tx.lid,
        assets.c.state == "ready")).mappings().first()
    require(asset, "NOT_FOUND", "File unavailable", 404)
    reasons, signature = dependencies(tx, asset)
    if not confirm:
        token, _ = issue(tx, "original", cmd.asset_id, signature)
        return dict(preview_token=token, protected=reasons, file_name=asset["original_name"],
                    sha256=asset["sha256"], bytes=asset["bytes"])
    require(not reasons and matches(tx, cmd.preview_token, "original", cmd.asset_id, signature),
            "ASSET_IN_USE", "Review file dependencies")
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
    note, = notes.get_many(tx.conn, tx.lid, [nid], body=cmd.action != "hold")
    row = note_proof(db, tx.conn, tx.library, notes.public(note))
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
    preview = cmd.action == "preview_release"
    if preview:
        token, _ = issue(tx, "draft_release", nid, signature)
    else:
        require(matches(tx, cmd.preview_token, "draft_release", nid, signature, consume=True),
                "PREVIEW_CHANGED", "Recheck the draft impact")
        release(tx, nid, holder)
    reasons = protections(tx, note, held, dependencies_before if preview else None)
    result = []
    for a in selected:
        aid = a["id"]
        protected = dependencies(tx, a)[0] if a["capture_id"] else reasons[aid]
        item = dict(id=aid)
        if preview:
            item.update(name=a["original_name"], sha256=a["sha256"], bytes=a["bytes"])
        result.append(dict(item, protected=protected))
    if preview:
        return {"preview_token": token, "files": result}
    return {"released": len(result), "files": result}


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
            notes.get_many(tx.conn, tx.lid, [id], check_only=True)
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

        return write_command(request, cmd, action)

    @app.get("/api/v1/deletion-previews/originals/{id}")
    def candidates(id: str, request: Request):
        require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            notes.get_many(conn, lid, [id], check_only=True)
            rows = conn.execute(select(assets.c.id, assets.c.original_name).where(
                assets.c.library_id == lid, assets.c.owner_note_id == id, assets.c.state == "ready",
                assets.c.id.not_in(select(refs.c.asset_id)))).mappings().all()
        return response(request, {"items":[dict(r) for r in rows]})

    @app.post("/api/v1/deletion-previews/originals")
    def preview(cmd: Review, request: Request):
        return write_command(request, cmd, lambda tx: review(tx,cmd))

    @app.post("/api/v1/deletions/originals")
    def remove(cmd: Remove, request: Request):
        return write_command(request, cmd, lambda tx: review(tx,cmd,True))
