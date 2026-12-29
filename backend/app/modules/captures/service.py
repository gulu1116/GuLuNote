"""速记原文、归日、附件引用、修订和补投影。"""

import hmac
from datetime import UTC, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.errors import Problem, require
from app.core.types import digest, iso, now
from app.infrastructure.edit import check, proof
from app.infrastructure.schema import events
from app.modules.assets.schema import assets, refs, uploads
from app.modules.notes import service as notes

from app.worker.queue import enqueue

from . import access, diary
from .calendar import CaptureTime, day_key
from .schema import captures as c, conversions as v


def original_timezone(tx, at):
    # 从当前库区逆向还原捕捉到同步之间的每次变更，历史断点留待核实。
    zone = tx.library["timezone"]
    changes = tx.conn.execute(select(events.c.delta).where(
        events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
        events.c.entity_type == "settings", events.c.effective_at > at.astimezone(UTC).replace(tzinfo=None),
    ).order_by(events.c.effective_at.desc(), events.c.after_revision.desc()))
    for (delta,) in changes:
        if "timezone" in delta.get("keys", []):
            if delta.get("timezone_after") != zone:
                return None
            zone = delta.get("timezone_before")
    return zone


def attachments(conn, lid, cid):
    return [dict(id=a.id, name=a.original_name, mime=a.mime, sha256=a.sha256, size=a.bytes)
            for a in conn.execute(select(assets).join(refs, refs.c.asset_id == assets.c.id).where(
                assets.c.library_id == lid, assets.c.capture_id == cid,
                refs.c.ref_kind == "capture", refs.c.ref_owner_id == cid,
                assets.c.state == "ready").order_by(assets.c.id))]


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
    for aid, thumbnail in found.items():
        tx.conn.execute(update(refs).where(
            refs.c.asset_id == aid, refs.c.ref_owner_id == cmd.capture_id,
            refs.c.ref_kind == "pending_insert").values(ref_kind="capture"))
        if thumbnail == "pending":
            enqueue(tx, "thumbnail", {"asset_id": aid}, "thumbnail:" + aid)


def targets(conn, lid, kind, sid):
    return [dict(conversion_id=t.id, target_id=t.target_id, target_type=t.target_type,
                 line_id=t.line_id, created_at=iso(t.created_at))
            for t in conn.execute(select(v).where(
                v.c.library_id == lid, v.c.source_type == kind, v.c.source_id == sid,
                v.c.undone_at.is_(None)).order_by(v.c.created_at.desc()))]


def detail(db, conn, lib, row):
    lid, cid = lib["id"], row["capture_id"]
    state = dict(
        capture_id=cid, markdown=row["body"], day_key=str(row["day_key"]),
        captured_at=iso(row["captured_at"]), synced_at=iso(row["synced_at"]),
        timezone=row["timezone"], trashed_at=iso(row["trashed_at"]),
        source=row["source_id"], processed=row["processed"],
        assets=attachments(conn, lid, cid), targets=targets(conn, lid, "capture", cid),
        **diary.projection(conn, lid, row),
    )
    return {**state, **proof(db, conn, lib, "capture", {"id": cid, "revision": row["revision"]}, state)}


def display(db, conn, lib, row, workflows):
    state = detail(db, conn, lib, row)
    if (workflows["inline_todos_enabled"]["value"] and workflows["capture_enabled"]["value"]
            and not row["trashed_at"] and "[" in row["body"]):
        from . import inline

        indexed = inline.rows(conn, lib["id"], "capture", row["capture_id"])
        # 禁用扫描时写入的条目没有定位凭据，显示需先按原文解析，转化另取已核行。
        if not indexed or indexed[0]["source_revision"] != row["revision"]:
            from app.modules.notes.document_parser import checkboxes
            indexed = checkboxes(row["body"])
        state["checkboxes"] = [
            dict(position=item["position"], checked=item["checked"], excerpt=item["excerpt"],
                 line_id=item.get("line_id")) for item in indexed
        ]
    return state


def original(db, tx, cid, cmd, *, trash=False):
    row = access.capture(tx, cid, trash=trash)
    state = detail(db, tx.conn, tx.library, row)
    check(cmd, state, cmd.expected_revision)
    return row, state


def receipt(db, tx, row):
    state = detail(db, tx.conn, tx.library, row)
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


def create(db, tx, cmd):
    access.permit(tx, "capture")
    require(cmd.markdown.strip() or cmd.asset_ids, "INVALID_INPUT", "Enter text or add a file", 422)
    cid = cmd.capture_id
    fingerprint = digest(cmd.model_dump(mode="json", exclude={"operation_id"}))
    old = tx.conn.execute(select(c).where(c.c.capture_id == cid)).mappings().first()
    if old:
        require(old["library_id"] == tx.lid and old["initial_hash"] == fingerprint
                and old["trashed_at"] is None, "CAPTURE_ID_CONFLICT", "Check the original capture")
        return receipt(db, tx, old)
    snapshot = CaptureTime(cid, cmd.captured_at, cmd.timezone, cmd.day_key)
    row = snapshot.verified(original_timezone(tx, cmd.captured_at))
    if cmd.source:
        notes.get(tx.conn, tx.lid, cmd.source)
    row.update(library_id=tx.lid, synced_at=now(), body=cmd.markdown, processed=False,
               revision=1, initial_hash=fingerprint, source_id=cmd.source, trashed_at=None)
    claim(tx, cmd)
    tx.conn.execute(c.insert().values(**row))
    tx.change("capture", cid, 1)
    tx.event("capture", cid, "create", None, 1, delta={"day_key": str(cmd.day_key)})
    from .inline import saved_capture
    saved_capture(tx, row)
    if not cmd.timeline_only and access.enabled(tx, "period"):
        # 投影失败只撤销子事务，同时还原内存里的变更序列。
        head = tx.head.copy()
        try:
            with tx.conn.begin_nested():
                diary.attach(tx, row)
                from app.modules.reflection.activity import record
                record(tx, cid, "", row["body"], edited_at=cmd.captured_at)
        except (Problem, IntegrityError):
            tx.head = head
    return receipt(db, tx, row)


def time_preview(db, tx, row, state, cmd):
    require(cmd.captured_at, "INVALID_INPUT", "Choose the corrected time", 422)
    day = day_key(cmd.captured_at, row["timezone"])
    dest = diary.projection(tx.conn, tx.lid, {**row, "day_key": day})
    values = dict(before=state["day_key"], after=str(day), note_id=state["note_id"],
                  target_id=dest["note_id"], target_revision=dest["note_revision"],
                  captured_at=cmd.captured_at.isoformat(), source_token=state["edit_token"])
    token = proof(db, tx.conn, tx.library, "capture_time", state, values)
    return {**values, "preview_token": token["edit_token"]}


def mutate(db, tx, cid, cmd, action):
    access.permit(tx, "capture")
    row, state = original(db, tx, cid, cmd, trash=action == "restore")
    values = {}
    if action == "attach-day":
        access.permit(tx, "period")
        if cmd.repair == "detach":
            diary.remove_link(tx, row, broken_only=True)
        elif state["projection_state"] == "attached":
            return receipt(db, tx, row)
        else:
            diary.attach(tx, row, cmd.repair)
    elif action == "trash":
        if diary.entry(tx.conn, tx.lid, cid):
            require(state["projection_state"] == "attached", "CHECK_SOURCE", "Check the original entry")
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
            preview = time_preview(db, tx, row, state, cmd)
            require(cmd.preview_token and hmac.compare_digest(cmd.preview_token.encode(),
                    preview["preview_token"].encode()), "PREVIEW_CHANGED", "Review the affected days")
            day = day_key(cmd.captured_at, row["timezone"])
            values.update(day_key=day, captured_at=cmd.captured_at.astimezone(UTC).replace(tzinfo=None))
            if row["day_key"] != day and diary.entry(tx.conn, tx.lid, cid):
                access.permit(tx, "period")
                diary.remove_link(tx, row)
                diary.attach(tx, {**row, **values})
        require(values, "INVALID_INPUT", "Specify the change", 422)
    from app.modules.reflection.activity import record

    attached = state["projection_state"] == "attached"
    previous = row["body"] if attached and not row["trashed_at"] else ""
    change(tx, row, action, **values)
    if action in {"attach-day", "restore", "trash"} or "body" in values:
        attached = diary.projection(tx.conn, tx.lid, row)["projection_state"] == "attached"
        new_body = row["body"] if attached and not row["trashed_at"] else ""
        record(tx, cid, previous, new_body, active="body" in values)
    return receipt(db, tx, row)


def timeline(db, conn, lib, workflows, before, days, limit, q, unprocessed, manage, trash):
    today = day_key(now(), lib["timezone"])
    query = select(c).where(c.c.library_id == lib["id"],
                            c.c.trashed_at.is_not(None) if trash else c.c.trashed_at.is_(None))
    if q:
        query = query.where(c.c.body.contains(q, autoescape=True))
    if unprocessed:
        query = query.where(c.c.processed.is_(False))
    start = None
    if not manage and not trash:
        require(limit in (30, 60, 90, 120, 180, 365), "INVALID_INPUT", "Invalid day limit", 422)
        end = min(before, today + timedelta(days=1)) if before else today + timedelta(days=1)
        floor = today - timedelta(days=limit - 1)
        start = max(floor, end - timedelta(days=days)) if end > floor else floor
        query = query.where(c.c.day_key >= start, c.c.day_key < end)
        if start == floor:
            start = None
    query = query.order_by(c.c.day_key.desc(), c.c.captured_at.desc(), c.c.capture_id.desc())
    return dict(today=str(today), timezone=lib["timezone"], next_before=str(start) if start else None,
                items=[display(db, conn, lib, r, workflows) for r in conn.execute(query).mappings()])
