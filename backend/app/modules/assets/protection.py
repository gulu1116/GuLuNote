"""清理原件独立于移除正文链接和解除附件关系。"""

from typing import Literal
from uuid import UUID, uuid5
from fastapi import Request
from sqlalchemy import delete, func, literal, select, update
from app.core.types import Command, digest
from app.core.errors import require
from app.http import response, write_command
from app.modules.notes import service as notes
from app.modules.notes.previews import issue, matches
from app.modules.notes.proofs import note_proof
from app.infrastructure.edit import check
from .dependencies import dependencies, protections
from app.worker.jobs import enqueue
from app.operations import lookup
from .schema import refs, assets, uploads
from .service import require_id


def release_pending(tx, upload, cmd):
    """仅解除暂存保护。磁盘原件仍须经过预览、确认和清理任务的再次核对。"""
    capture = cmd.capture_id is not None
    source = lookup(tx, cmd.upload_operation_id)
    require(source and source["route"] == "POST /uploads", "ASSET_IN_USE",
            "请核对速记和原上传回执" if capture else "缺少原上传回执")
    proof = source["response_json"]
    if capture:
        valid = (cmd.authorization_version == str(upload["capture_authorization"])
                 and upload["capture_id"] == cmd.capture_id and upload["note_id"] is None
                 and upload["expected_bytes"] == upload["received_bytes"])
    else:
        valid = (cmd.authorization_version == str(tx.head["authorization_version"])
                 and proof.get("authorization_version") == cmd.authorization_version
                 and proof.get("writer_id") == cmd.writer_id and upload["category"] == "image"
                 and upload["note_id"] == cmd.note_id)
    require(cmd.library_id == tx.lid and valid and proof.get("upload_id") == upload["id"]
            and upload["state"] == "finalized" and upload["reserved_asset_id"] == cmd.asset_id
            and upload["sha256"] == cmd.sha256, "ASSET_IN_USE",
            "请核对速记和原上传回执" if capture else "请核对原上传及写入者")

    original = select(assets.c.id).where(
        assets.c.id == cmd.asset_id, assets.c.library_id == tx.lid,
        assets.c.upload_id == upload["id"], assets.c.owner_note_id == cmd.note_id,
        assets.c.sha256 == cmd.sha256, assets.c.state == "ready")
    if capture:
        original = original.where(assets.c.capture_id == cmd.capture_id, assets.c.bytes == upload["received_bytes"])
    require(tx.conn.scalar(original), "ASSET_IN_USE", "无法核对速记原件" if capture else "无法核对原件")
    if capture:
        held = tx.conn.execute(select(refs.c.ref_kind, refs.c.ref_owner_id).where(
            refs.c.asset_id == cmd.asset_id)).all()
        require(held == [("pending_insert", cmd.capture_id)], "ASSET_IN_USE", "原件已引用或暂存关系已变化")

    released = tx.conn.execute(delete(refs).where(
        refs.c.asset_id == cmd.asset_id, refs.c.ref_kind == "pending_insert",
        refs.c.ref_owner_id == (cmd.capture_id or cmd.note_id))).rowcount
    if capture:
        tx.conn.execute(update(uploads).where(uploads.c.id == upload["id"]).values(state="cancelled"))
    if released:
        tx.change("asset", cmd.asset_id, 1, "detached")
        if not capture:
            tx.head["search_revision"] += 1
    return {"state": "finalized", "released": bool(released), "asset_id": cmd.asset_id}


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


def _owned(tx, nid, ids, states):
    query = select(assets.c.id).where(assets.c.library_id == tx.lid, assets.c.owner_note_id == nid,
                                      assets.c.state.in_(states))
    if ids:
        found = tx.conn.scalars(query.where(assets.c.id.in_(ids)))
        require(set(found) == ids, "ASSET_NOT_READY", "Check file ownership")
    return query


def device_guard(tx, nid, cmd):
    """Persist a conservative owner scope until an explicit, scoped recheck."""
    note = notes.get(tx.conn, tx.lid, nid, body=cmd.action != "hold")
    row = note_proof(tx, notes.public(note))
    check(cmd, row, cmd.expected_revision)
    require(cmd.authorization_version == row["authorization_version"],
            "EDIT_TOKEN_INVALID", "Reopen the original note")
    require_id(cmd.device_id, "device")
    # v5 keeps owner-scope holds disjoint from legacy v4 writer-only pins.
    holder = str(uuid5(UUID(tx.epoch), ":".join((tx.lid, nid, cmd.device_id, cmd.writer_id))))
    owned = _owned(tx, nid, set(cmd.asset_ids), ("ready", "delete_pending"))
    match = ((refs.c.asset_id == assets.c.id) & (refs.c.ref_kind == "draft") &
             (refs.c.ref_owner_id == holder))
    if cmd.action == "hold":
        count = tx.conn.scalar(owned.with_only_columns(func.count(assets.c.id)))
        if count:
            missing = owned.outerjoin(refs, match).where(refs.c.asset_id.is_(None))
            tx.conn.execute(refs.insert().from_select(
                ["asset_id", "ref_kind", "ref_owner_id"],
                missing.add_columns(literal("draft"), literal(holder)).order_by(assets.c.id)))
        return {"protected": count}
    require(not cmd.asset_ids, "INVALID_INPUT", "Confirm the entire writer scope", 422)
    selected = tx.conn.execute(owned.with_only_columns(
        assets.c.id, assets.c.owner_note_id, assets.c.upload_id, assets.c.capture_id,
        assets.c.original_name, assets.c.bytes, assets.c.sha256, assets.c.state
    ).join(refs, match).order_by(assets.c.id)).mappings().all()
    held = [a["id"] for a in selected]
    links = sorted(tuple(r) for r in tx.conn.execute(select(refs).where(refs.c.asset_id.in_(held)))) if held else []
    signature = digest([tx.lid, tx.epoch, nid, holder, row["edit_token"], links,
                        [(a["id"], a["sha256"], a["state"]) for a in selected]])
    preview = cmd.action == "preview_release"
    if preview:
        token, _ = issue(tx, "draft_release", nid, signature)
    else:
        require(matches(tx, cmd.preview_token, "draft_release", nid, signature, consume=True),
                "PREVIEW_CHANGED", "Recheck the draft impact")
        release(tx, nid, holder)
        links = [r for r in links if r[1:] != ("draft", holder)]
    reasons = protections(tx, note, held, links)
    result = []
    for a in selected:
        aid = a["id"]
        protected = dependencies(tx, a)[0] if a["capture_id"] else reasons[aid]
        item = dict(id=aid)
        if preview:
            item.update(name=a["original_name"], sha256=a["sha256"], bytes=a["bytes"])
        item["protected"] = protected
        result.append(item)
    if preview:
        return {"preview_token": token, "files": result}
    return {"released": len(result), "files": result}


def register(app):
    db = app.state.db

    @app.put("/api/v1/notes/{id}/draft-assets")
    def draft_assets(id: str, cmd: Pin, request: Request):
        def action(tx):
            require_id(cmd.writer_id, "writer")
            if cmd.action:
                if cmd.action != "hold":
                    require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
                return device_guard(tx, id, cmd)
            require(not cmd.device_id, "INVALID_INPUT", "Specify device action", 422)
            notes.require_notes(tx.conn, tx.lid, id)
            ids = set(cmd.asset_ids)
            _owned(tx, id, ids, ("ready",))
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
            notes.require_notes(conn, lid, id)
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
