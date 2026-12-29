"""以库头锁保护的选择快照限制确认范围。"""

from datetime import timedelta
from types import SimpleNamespace
from typing import Literal

from fastapi import Request
from pydantic import Field, StrictBool
from sqlalchemy import select, update

from app.core.errors import Problem, require
from app.core.types import Command, Counter, Input, uid, now, iso, name_parts
from app.main import respond
from app.infrastructure.uow import transact
from app.modules.catalog.schema import folders, note_tags, sections, tags
from . import lifecycle, service, editing
from .schema import batches, batch_items, notes


class Selection(Input):
    section_id: str | None = None
    folder_id: str | None = None
    tag_id: str | None = None
    favorite: bool = False
    archived: bool = False


class Preview(Command):
    action: Literal["select", "move", "add", "remove", "favorite", "archive", "trash", "export"]
    target: str | None = None
    value: StrictBool | None = None
    selected: dict[str, Counter] | None = None
    selection_id: str | None = None
    matching: Selection | None = None


class Confirm(Command):
    batch_id: str
    note_ids: list[str] = Field(min_length=1)


def selection(tx, cmd):
    require((cmd.selected is None) != (cmd.matching is None), "INVALID_INPUT", "Choose one scope", 422)
    if cmd.selection_id:
        fixed = tx.conn.scalar(select(batches.c.parameters).where(
            batches.c.id == cmd.selection_id, batches.c.library_id == tx.lid,
            batches.c.epoch == tx.epoch, batches.c.expires_at > now()))
        require(fixed and fixed["action"] == "select" and
                fixed["authorization"] == str(tx.head["authorization_version"]),
                "PREVIEW_CHANGED", "请重新选择匹配项")
        original = {nid: str(rev) for nid, rev in tx.conn.execute(
            select(batch_items.c.note_id, batch_items.c.revision)
            .where(batch_items.c.batch_id == cmd.selection_id))}
        require(cmd.selected and all(original.get(nid) == rev for nid, rev in cmd.selected.items()),
                "PREVIEW_CHANGED", "选择范围或修订发生变化")
    if cmd.selected is not None:
        return cmd.selected
    scope = cmd.matching
    q = select(notes.c.id, notes.c.revision).join(folders, folders.c.id == notes.c.folder_id).where(
        notes.c.library_id == tx.lid, notes.c.state == "active", folders.c.state == "active",
        notes.c.archived_at.is_not(None) if scope.archived else notes.c.archived_at.is_(None))
    if scope.section_id:
        q = q.where(folders.c.section_id == scope.section_id)
    if scope.folder_id:
        q = q.where(notes.c.folder_id == scope.folder_id)
    if scope.favorite:
        q = q.where(notes.c.is_favorite.is_(True))
    if scope.tag_id:
        require(tx.conn.scalar(select(tags.c.id).where(
            tags.c.id == scope.tag_id, tags.c.library_id == tx.lid)),
            "INVALID_INPUT", "标签已变化", 422)
        q = q.where(notes.c.id.in_(select(note_tags.c.note_id).where(note_tags.c.tag_id == scope.tag_id)))
    return {nid: str(rev) for nid, rev in tx.conn.execute(q)}


def eligibility(tx, params, selected):
    """Resolve the same action against the current snapshot for both steps."""
    action, target, value = params["action"], params["target"], params["value"]
    current = {r.id: r for r in tx.conn.execute(
        select(notes.c.id, notes.c.revision, notes.c.folder_id, notes.c.is_favorite,
               notes.c.archived_at, sections.c.code)
        .join(folders, folders.c.id == notes.c.folder_id)
        .join(sections, sections.c.id == folders.c.section_id)
        .where(notes.c.library_id == tx.lid, notes.c.state == "active",
               notes.c.id.in_(selected), folders.c.state == "active"))}
    missing, tagged = False, set()
    if action == "move":
        missing = not tx.conn.scalar(select(folders.c.id).where(
            folders.c.id == target, folders.c.library_id == tx.lid, folders.c.state == "active"))
    if action in {"add", "remove"}:
        match = (tags.c.name_key_hash == name_parts(target, 128)[2] if action == "add"
                 else tags.c.id == target)
        tag = tx.conn.scalar(select(tags.c.id).where(tags.c.library_id == tx.lid, match))
        missing = not tag and action == "remove"
        if tag:
            tagged = set(tx.conn.scalars(select(note_tags.c.note_id).where(
                note_tags.c.tag_id == tag, note_tags.c.note_id.in_(selected))))

    def reason(nid, rev):
        row = current.get(nid)
        if not row or str(row.revision) != str(rev):
            return "REVISION_CONFLICT"
        if missing:
            return "MISSING_TARGET"
        if action == "favorite" and value and row.code == "inbox":
            return "INBOX_FAVORITE"
        if (action == "add" and nid in tagged or action == "remove" and nid not in tagged
                or action == "move" and target == row.folder_id
                or action == "archive" and bool(row.archived_at) == value
                or action == "favorite" and bool(row.is_favorite) == value):
            return "NO_CHANGES"

    return {nid: why for nid, rev in selected.items() if (why := reason(nid, rev))}


def preview(tx, cmd):
    require(cmd.library_id == tx.lid, "LIBRARY_EPOCH_CHANGED", "Reopen the list")
    if cmd.action in {"move", "add", "remove"}:
        require(cmd.target, "INVALID_INPUT", "Missing target", 422)
    if cmd.action in {"archive", "favorite"}:
        require(cmd.value is not None, "INVALID_INPUT", "Missing target state", 422)
    selected = selection(tx, cmd)
    require(selected, "INVALID_INPUT", "No selection", 422)
    params = dict(action=cmd.action, target=cmd.target, value=cmd.value,
                  tree_revision=str(tx.head["tree_revision"]), dependencies={},
                  authorization=str(tx.head["authorization_version"]))
    if cmd.matching:
        params["matching"] = cmd.matching.model_dump()
    bid, expiry = uid(), now() + timedelta(minutes=5)
    reasons = eligibility(tx, params, selected)
    groups = {"ready": [], "conflict": [], "skipped": []}
    rows, impacts = [], {}
    for nid, rev in selected.items():
        status = ("skipped" if reasons.get(nid) == "NO_CHANGES" else
                  "conflict" if nid in reasons else "ready")
        if status == "ready" and cmd.action == "trash":
            params["dependencies"][nid], impacts[nid] = lifecycle.impact(tx, "note", nid, recycling=True)
        rows.append(dict(batch_id=bid, note_id=nid, revision=int(rev), status=status))
        groups[status].append(nid)
    tx.conn.execute(batches.insert().values(
        id=bid, library_id=tx.lid, epoch=tx.epoch, parameters=params, expires_at=expiry))
    tx.conn.execute(batch_items.insert(), rows)
    return dict(batch_id=bid, total=len(rows), ready=groups["ready"], conflicts=groups["conflict"],
                skipped=groups["skipped"], reasons=reasons, impacts=impacts,
                revisions=selected, expires_at=iso(expiry))


def apply_item(db, tx, params, item, batch_id):
    from .routes import Metadata

    nid, revision = item["note_id"], str(item["revision"])
    row = editing.detail(db, tx.conn, tx.library, nid)
    require(row["revision"] == revision, "REVISION_CONFLICT", "Recheck this note")
    action, target = params["action"], params["target"]
    cmd = SimpleNamespace(expected_revision=revision, value=params["value"])
    if action == "archive":
        lifecycle.archive(tx, row, cmd.value, batch_id=batch_id)
    elif action == "favorite":
        if row["is_favorite"] != cmd.value:
            service.metadata(tx, nid, cmd, action)
            tx.event("note", nid, action, int(revision), int(revision)+1, delta={"is_favorite":cmd.value, "previous":row["is_favorite"], "batch_id":batch_id})
    elif action != "export":
        fields = {
            "move": dict(target_folder_id=target, expected_tree_revision=params["tree_revision"]),
            "add": dict(new_tag_names=[target]),
            "remove": dict(remove_tag_ids=[target]),
        }
        editing.patch(db, tx, row, Metadata(
            operation_id=tx.operation_id, library_id=tx.lid, library_epoch=tx.epoch,
            expected_revision=revision, edit_token=row["edit_token"], **fields[action]), batch_id=batch_id)


def confirm(db, tx, cmd):
    params = tx.conn.scalar(select(batches.c.parameters).where(
        batches.c.library_id == tx.lid, batches.c.epoch == tx.epoch,
        batches.c.id == cmd.batch_id, batches.c.expires_at > now()))
    require(params and params["authorization"] == str(tx.head["authorization_version"]),
            "PREVIEW_CHANGED", "Recheck the selection")
    require(params["action"] != "select", "INVALID_INPUT", "请先预览具体操作", 422)
    items = tx.conn.execute(select(batch_items).where(
        batch_items.c.batch_id == cmd.batch_id, batch_items.c.note_id.in_(cmd.note_ids))).mappings().all()
    require(len(items) == len(cmd.note_ids) and all(i["status"] not in {"conflict", "skipped"} for i in items),
            "INVALID_INPUT", "Confirm only available items", 422)
    result = {}
    ready = []
    for item in items:
        if item["status"] != "ready":
            result[item["note_id"]] = item["status"]
        else:
            ready.append(item)
    reasons = eligibility(tx, params, {i["note_id"]: i["revision"] for i in ready})
    for nid, why in reasons.items():
        tx.conn.execute(update(batch_items).where(
            batch_items.c.batch_id == cmd.batch_id, batch_items.c.note_id == nid).values(status=why))
        result[nid] = why
    ready = [i for i in ready if i["note_id"] not in reasons]
    if params["action"] == "trash":
        return trash(tx, cmd, params, result, ready)
    successful = []
    for item in ready:
        nid = item["note_id"]
        before = tx.head.copy()
        try:
            with tx.conn.begin_nested():
                apply_item(db, tx, params, item, cmd.batch_id)
            status = "success"
            successful.append(nid)
        except Problem as exc:
            tx.head = before
            status = exc.code
        result[nid] = status
        tx.conn.execute(update(batch_items).where(
            batch_items.c.batch_id == cmd.batch_id, batch_items.c.note_id == nid).values(status=status))
    data = {"items": result, "batch_id": cmd.batch_id}
    if params["action"] == "export" and successful:
        from app.modules.transfer.service import create_export
        data.update(create_export(tx, SimpleNamespace(
            kind="note_markdown", target_ids=successful, operation_id=tx.operation_id, include_assets=True)))
    return data


def trash(tx, cmd, params, result, items):
    # 在改变任何成员前复核全部依赖，同一任务跨多篇只更新一次。
    valid = {}
    for item in items:
        nid = item["note_id"]
        try:
            signature, _ = lifecycle.impact(tx, "note", nid, recycling=True)
            require(signature == params["dependencies"][nid], "PREVIEW_CHANGED", "Recheck links")
            valid[nid] = SimpleNamespace(expected_revision=str(item["revision"]))
        except Problem as exc:
            result[nid] = exc.code
    with lifecycle.availability(tx, valid, False):
        for nid, command in valid.items():
            lifecycle.recycle(tx, nid, "note", command)
            result[nid] = "success"
    for item in items:
        nid = item["note_id"]
        tx.conn.execute(update(batch_items).where(
            batch_items.c.batch_id == cmd.batch_id, batch_items.c.note_id == nid).values(status=result[nid]))
    return {"items": result, "batch_id": cmd.batch_id}


def register(app):
    db = app.state.db

    @app.post("/api/v1/notes/batch-preview")
    def preview_batch(cmd: Preview, request: Request):
        return respond(request, transact(db, cmd, "POST /notes/batch-preview", lambda tx: preview(tx, cmd)))

    @app.post("/api/v1/notes/batch")
    def confirm_batch(cmd: Confirm, request: Request):
        return respond(request, transact(db, cmd, "POST /notes/batch", lambda tx: confirm(db, tx, cmd)))
