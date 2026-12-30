"""速记原文、归日、附件引用、修订和补投影。"""

import hmac
from contextlib import suppress
from datetime import UTC

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.errors import Problem, require
from app.core.types import digest, now
from app.infrastructure.edit import check
from app.infrastructure.schema import events
from app.modules.assets.jobs import enqueue_assets
from app.modules.assets.schema import assets, refs, uploads
from app.modules.notes import service as notes
from app.modules.notes.document_parser import Markdown
from app.modules.writing.progress import record

from . import access, diary, queries
from .calendar import CaptureTime, day_key
from .schema import captures as c, period_bindings


def original_timezone(tx, at):
    # 从当前库区逆向还原捕捉到同步之间的每次变更，历史断点留待核实。
    zone = tx.library["timezone"]
    try:
        since = at.astimezone(UTC).replace(tzinfo=None)
    except OverflowError:
        return None
    changes = tx.conn.execute(select(events.c.delta).where(
        events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
        events.c.entity_type == "settings", events.c.effective_at > since,
    ).order_by(events.c.effective_at.desc(), events.c.after_revision.desc()))
    for (delta,) in changes:
        if "timezone" in delta.get("keys", []):
            if delta.get("timezone_after") != zone:
                return None
            zone = delta.get("timezone_before")
    return zone


def claim(tx, cmd):
    if not cmd.asset_ids:
        return
    # 仅认领此次选择的完整原件。同一输入的其他暂存件保留各自取消凭据。
    found = dict(tx.conn.execute(
        select(assets.c.id, assets.c.thumbnail_status)
        .join(uploads, uploads.c.id == assets.c.upload_id)
        .where(
            assets.c.id.in_(cmd.asset_ids),
            assets.c.library_id == tx.lid, assets.c.capture_id == cmd.capture_id,
            assets.c.owner_note_id.is_(None), uploads.c.note_id.is_(None),
            assets.c.state == "ready", uploads.c.state == "finalized",
            uploads.c.reserved_asset_id == assets.c.id,
            uploads.c.epoch == tx.epoch, uploads.c.library_id == tx.lid,
            uploads.c.capture_id == cmd.capture_id,
            uploads.c.capture_authorization == tx.head["authorization_version"],
            assets.c.sha256 == uploads.c.sha256, assets.c.bytes == uploads.c.expected_bytes,
            assets.c.bytes == uploads.c.received_bytes,
        )
    ).all())
    pending = set(tx.conn.execute(select(refs).where(refs.c.asset_id.in_(cmd.asset_ids))))
    require(len(found) == len(cmd.asset_ids)
            and pending == {(aid, "pending_insert", cmd.capture_id) for aid in cmd.asset_ids},
            "ASSET_NOT_READY", "Wait for the selected attachments", 422)
    tx.conn.execute(update(refs).where(
        refs.c.asset_id.in_(cmd.asset_ids), refs.c.ref_owner_id == cmd.capture_id,
        refs.c.ref_kind == "pending_insert").values(ref_kind="capture"))
    enqueue_assets(tx, "thumbnail", (
        {"asset_id": aid} for aid, status in found.items() if status == "pending"
    ))


def original(tx, cid, cmd, *, trash=False):
    row, state = queries.source(tx, cid, trash=trash)
    check(cmd, state, cmd.expected_revision)
    return row, state


def receipt(state):
    return {k: state[k] for k in (
        "id", "revision", "day_key", "edit_token", "projection_state", "note_id", "block_id",
        "library_id", "library_epoch", "authorization_version")}


def change(tx, row, action, **values):
    before = row["revision"]
    row.update(**values, revision=before + 1)
    cid = row["capture_id"]
    tx.conn.execute(update(c).where(c.c.library_id == tx.lid, c.c.capture_id == cid)
                    .values(**values, revision=row["revision"]))
    tx.change("capture", cid, row["revision"])
    tx.event("capture", cid, action, before, row["revision"], delta={"fields": sorted(values)})
    if "body" in values or "day_key" in values:
        from .inline import saved_capture
        saved_capture(tx, row)
    else:
        from .inline import scope, t

        tx.conn.execute(update(t).where(scope(tx.lid, "capture", cid),
                        t.c.source_revision == before).values(source_revision=row["revision"]))


def create(tx, cmd):
    access.permit(tx, "capture")
    require(cmd.markdown.strip() or cmd.asset_ids, "INVALID_INPUT", "Enter text or add a file", 422)
    cid = cmd.capture_id
    fingerprint = digest(cmd.model_dump(mode="json", exclude={"operation_id"}))
    old = tx.conn.execute(select(c).where(c.c.capture_id == cid)).mappings().first()
    if old:
        require(old["library_id"] == tx.lid and old["initial_hash"] == fingerprint
                and old["trashed_at"] is None, "CAPTURE_ID_CONFLICT", "Check the original capture")
        return receipt(queries.detail(tx, old))
    snapshot = CaptureTime(cid, cmd.captured_at, cmd.timezone, cmd.day_key)
    row = snapshot.verified(original_timezone(tx, cmd.captured_at))
    if cmd.source:
        notes.require_notes(tx.conn, tx.lid, cmd.source)
    row.update(library_id=tx.lid, synced_at=now(), body=cmd.markdown, processed=False,
               revision=1, initial_hash=fingerprint, source_id=cmd.source, trashed_at=None)
    claim(tx, cmd)
    tx.conn.execute(c.insert().values(**row))
    tx.change("capture", cid, 1)
    tx.event("capture", cid, "create", None, 1, delta={"day_key": str(cmd.day_key)})
    from .inline import saved_capture
    saved_capture(tx, row)
    if not cmd.timeline_only and access.enabled(tx, "period"):
        with suppress(Problem, IntegrityError):
            with tx.savepoint():
                item = diary.attach(tx, row)
                record(tx, cid, "", Markdown(row["body"]), edited_at=cmd.captured_at)
            row.update(item)  # Publish only after the whole savepoint succeeded.
    return receipt(queries.detail(tx, row))


def time_preview(tx, row, state, cmd):
    require(cmd.captured_at, "INVALID_INPUT", "Choose the corrected time", 422)
    try:
        day = day_key(cmd.captured_at, row["timezone"])
    except OverflowError as exc:
        raise Problem("CAPTURE_TIME_UNVERIFIED", "Check the capture time") from exc
    if day == row["day_key"]:
        target, revision = state["note_id"], state["note_revision"]
    else:
        dest = diary.day_header(tx.conn, tx.lid, period_bindings.c.day_key == day)
        target, revision = dest["note_id"], dest.get("revision")
    values = dict(before=state["day_key"], after=str(day), note_id=state["note_id"],
                  target_id=target, target_revision=revision,
                  captured_at=cmd.captured_at.isoformat(), source_token=state["edit_token"])
    token = tx.sign("capture_time", state, values)
    return {**values, "preview_token": token["edit_token"]}, day


def mutate(tx, cid, cmd, action):
    access.permit(tx, "capture")
    row, state = original(tx, cid, cmd, trash=action == "restore")
    # The public state hides entries on unavailable days.
    linked = row["block_id"] is not None
    attached = state["projection_state"] == "attached"
    values = {}
    if action == "attach-day":
        access.permit(tx, "period")
        if cmd.repair == "detach":
            diary.remove_link(tx, state, broken_only=True)
            row.update(block_id=None, note_id=None)
        elif attached:
            return receipt(state)
        else:
            row.update(diary.attach(tx, row, cmd.repair))
    elif action == "trash":
        require(attached or not linked, "CHECK_SOURCE", "Check the original entry")
        values["trashed_at"] = now()
    elif action == "restore":
        values["trashed_at"] = None
    else:
        if cmd.markdown is not None:
            require(cmd.markdown.strip() or state["assets"], "INVALID_INPUT", "Enter text", 422)
            values["body"] = cmd.markdown
        if cmd.processed is not None:
            values["processed"] = cmd.processed
        if cmd.captured_at is not None:
            preview, day = time_preview(tx, row, state, cmd)
            require(cmd.preview_token and hmac.compare_digest(cmd.preview_token.encode(),
                    preview["preview_token"].encode()), "PREVIEW_CHANGED", "Review the affected days")
            values.update(day_key=day, captured_at=cmd.captured_at.astimezone(UTC).replace(tzinfo=None))
            if row["day_key"] != day and linked:
                access.permit(tx, "period")
                diary.remove_link(tx, state)
                row.update(diary.attach(tx, dict(capture_id=cid, day_key=day, block_id=None)))
        require(values, "INVALID_INPUT", "Specify the change", 422)

    previous = row["body"] if attached and not row["trashed_at"] else ""
    change(tx, row, action, **values)
    # Moving days or changing bindings can rewrite notes under this same lock.
    reload = action == "attach-day" or str(row["day_key"]) != state["day_key"]
    current = queries.detail(tx, row, previous=state, refresh_diary=reload)
    if action in {"attach-day", "restore", "trash"} or "body" in values:
        visible = current["projection_state"] == "attached" and not row["trashed_at"]
        record(tx, cid, previous, Markdown(row["body"] if visible else ""), active="body" in values)
    return receipt(current)
