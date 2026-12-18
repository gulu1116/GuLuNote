"""转化只调用现有笔记和任务写服务。预览与撤销均绑定当次源和关系。"""

from datetime import UTC, date
import hmac
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Request
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import select, update

from app.core.errors import Problem, require
from app.core.types import Input, digest, iso, now, uid
from app.infrastructure.edit import check, note_proof, proof, task_proof
from app.infrastructure.schema import events
from app.infrastructure.uow import locked_tx, transact
from app.main import respond, response
from app.modules.assets.schema import refs
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import tags
from app.modules.notes import editing, lifecycle, service as notes
from app.modules.notes.routes import Metadata, New as NewNote
from app.modules.properties import NoteType
from app.modules.tasks import service as tasks
from app.modules.tasks.routes import New as NewTask

from . import access, diary, inline, service
from .models import Id, Modify
from .schema import conversions as v, captures


class Fields(Input):
    title: str | None = Field(default=None, max_length=512)
    folder_id: Id | None = None
    note_type: NoteType | None = None
    tag_ids: list[Id] = []
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    start_at: str | None = None
    end_at: str | None = None
    note_ids: list[Id] = []


class Preview(Modify):
    source_type: Literal["note", "capture"]
    source_id: Id
    block_id: Id | None = None
    line_id: Id | None = None
    line_hash: str | None = None
    checked_before: StrictBool | None = None
    target_type: Literal["task", "note"]
    fields: Fields
    asset_ids: list[Id] = []
    check_source: StrictBool = True
    another: StrictBool = False

    @model_validator(mode="after")
    def line_fields(self):
        present = [x is not None for x in (
            self.block_id, self.line_id, self.line_hash, self.checked_before)]
        if any(present) != all(present) or (self.source_type == "note" and not all(present)):
            raise ValueError("Select one complete checkbox or a whole capture")
        return self


class Confirm(Preview):
    preview_token: str


def source(db, tx, kind, sid):
    if kind == "capture":
        access.permit(tx, "capture")
        row = access.capture(tx, sid)
        return row, service.detail(db, tx.conn, tx.library, row)
    access.permit(tx, "inline_todos")
    row = notes.get(tx.conn, tx.lid, sid)
    require(not row["archived_at"] and not inline.TEMPLATES.intersection(
        inline.path_of(tx.conn, tx.lid, row["folder_id"]).split("/")),
        "NOT_FOUND", "Source unavailable", 404)
    state = note_proof(db, tx.conn, tx.library, notes.public(row))
    state.update(markdown=row["markdown"], targets=service.targets(tx.conn, tx.lid, kind, sid),
                 assets=[])
    return row, state


def preview(db, tx, cmd):
    from .routes import verify

    verify(tx, cmd)
    row, state = source(db, tx, cmd.source_type, cmd.source_id)
    check(cmd, state, cmd.expected_revision)
    if cmd.line_id:
        access.permit(tx, "inline_todos")
    line = inline.verified_line(tx.conn, tx.lid, cmd.source_type, cmd.source_id,
                                row["revision"], state["markdown"], cmd)
    require(sorted(cmd.asset_ids) == sorted(a["id"] for a in state["assets"]),
            "PREVIEW_CHANGED", "Recheck the attachments")
    existing = next((r for r in state["targets"] if r["line_id"] == cmd.line_id), None)
    if existing and not cmd.another:
        access.target(tx, existing["target_type"], existing["target_id"])
    fields = cmd.fields
    body = state["markdown"]
    title = fields.title
    if title is None:
        title = line["excerpt"] if line else next((s for s in body.splitlines() if s.strip()), "")
        if not title.strip() and state["assets"]:
            at = row["captured_at"].replace(tzinfo=UTC).astimezone(ZoneInfo(row["timezone"]))
            title = f"图片记录 · {at:%Y-%m-%d %H:%M}"
    require(0 < len(title.strip()) <= 512, "INVALID_INPUT", "Check the title length", 422)
    dependencies = {"tree": tx.head["tree_revision"], "timezone": tx.library["timezone"]}
    if cmd.target_type == "task":
        require(not fields.folder_id and not fields.note_type and not fields.tag_ids,
                "INVALID_INPUT", "Check task fields", 422)
        dependencies["linked"] = [notes.get(tx.conn, tx.lid, nid)["revision"]
                                  for nid in fields.note_ids]
    else:
        require(not fields.note_ids and not fields.start_at and not fields.end_at
                and not fields.plan_start and fields.plan_kind == "none", "INVALID_INPUT",
                "Check note fields", 422)
        if fields.folder_id:
            dependencies["folder"] = catalog.folder(tx.conn, tx.lid, fields.folder_id)["revision"]
        selected = tx.conn.execute(select(tags.c.id, tags.c.name).where(
            tags.c.library_id == tx.lid, tags.c.id.in_(fields.tag_ids)).order_by(tags.c.id))
        dependencies["tags"] = [list(r) for r in selected]
        require(len(dependencies["tags"]) == len(fields.tag_ids), "INVALID_INPUT", "Check tags", 422)
    inputs = cmd.model_dump(mode="json", exclude={"operation_id", "preview_token"}, exclude_unset=True)
    sign = proof(db, tx.conn, tx.library, "conversion_preview", state,
                 [inputs, dependencies, state["targets"], state["assets"], title])
    result = dict(title=title.strip(), markdown=body, assets=state["assets"],
                  existing=existing if not cmd.another else None, preview_token=sign["edit_token"])
    return result, row, line


def new_target(db, tx, cmd, view):
    common = dict(operation_id=tx.operation_id, library_id=tx.lid, library_epoch=tx.epoch)
    body = view["markdown"]
    for asset in view["assets"]:
        body += f"\n\n[附件 · {asset['name']}](/api/v1/assets/{asset['id']}/download)"
    f = cmd.fields
    if cmd.target_type == "task":
        return tasks.save(tx, NewTask(
            **common, title=view["title"], description=body, note_ids=f.note_ids,
            plan_kind=f.plan_kind, plan_start=f.plan_start, start_at=f.start_at, end_at=f.end_at))
    result = notes.create(tx, NewNote(**common, title=view["title"], markdown=body,
                                      folder_id=f.folder_id))
    if f.note_type or f.tag_ids:
        state = editing.detail(db, tx.conn, tx.library, result["id"])
        result = editing.patch(db, tx, result["id"], Metadata(
            **common, expected_revision=state["revision"], edit_token=state["edit_token"],
            note_type=f.note_type, add_tag_ids=f.tag_ids))
    return result


def target_hash(db, tx, kind, tid):
    row = access.target(tx, kind, tid)
    if kind == "task":
        return task_proof(db, tx.conn, tx.library, row)["state_hash"]
    # 引用方可独立修改，目标修订相同不足以证明仍可回收。
    linked = list(tx.conn.scalars(select(captures.c.capture_id).where(
        captures.c.library_id == tx.lid, captures.c.source_id == tid).order_by(captures.c.capture_id)))
    derived = list(tx.conn.scalars(select(v.c.id).where(v.c.library_id == tx.lid,
        v.c.source_type == "note", v.c.source_id == tid, v.c.undone_at.is_(None)).order_by(v.c.id)))
    impact = lifecycle.impact(tx, "note", tid, recycling=True)[0]
    return digest([note_proof(db, tx.conn, tx.library, notes.public(row))["state_hash"],
                   impact, linked, derived])


def result(row):
    return dict(conversion_id=row["id"], source_id=row["source_id"],
                source_type=row["source_type"], source_revision=str(row["source_revision"]),
                target_id=row["target_id"], target_type=row["target_type"],
                target_revision=str(row["target_revision"]), checked_before=row["checked_before"],
                processed=row["source_type"] == "capture", created_at=iso(row["created_at"]))


def apply_source(tx, kind, sid, row, line, values, checked, action):
    toggle = line and checked is not None and line["checked"] != checked
    if toggle:
        tx.checkbox_source = sid
    if kind == "capture":
        if toggle:
            values["body"] = inline.toggle(row["body"], line, checked)
        service.change(tx, row, action, **values)
        return row["revision"]
    if toggle:
        saved = diary.save_body(tx, row, inline.toggle(row["markdown"], line, checked))
        return int(saved["revision"])
    return row["revision"]


def confirm(db, tx, cmd):
    view, row, line = preview(db, tx, cmd)
    require(hmac.compare_digest(cmd.preview_token.encode(), view["preview_token"].encode()),
            "PREVIEW_CHANGED", "Review the selected source and target")
    if existing := view["existing"]:
        return result(access.conversion(tx, existing["conversion_id"]))
    target = new_target(db, tx, cmd, view)
    cid = uid()
    converted = dict(id=cid, operation_id=tx.operation_id, library_id=tx.lid,
                     source_type=cmd.source_type, source_id=cmd.source_id,
                     source_before=row["revision"], processed_before=row.get("processed"),
                     block_id=cmd.block_id, line_id=cmd.line_id, checked_before=cmd.checked_before,
                     check_source=bool(line and cmd.check_source), target_type=cmd.target_type,
                     target_id=target["id"], target_revision=int(target["revision"]), created_at=now())
    converted["source_revision"] = apply_source(
        tx, cmd.source_type, cmd.source_id, row, line, {"processed": True},
        True if cmd.check_source else None, "convert")
    converted["target_hash"] = target_hash(db, tx, cmd.target_type, target["id"])
    tx.conn.execute(v.insert().values(**converted))
    for aid in cmd.asset_ids:
        tx.conn.execute(refs.insert().values(asset_id=aid, ref_kind="conversion", ref_owner_id=cid))
    tx.change("conversion", cid, 1)
    tx.event("conversion", cid, "create", None, 1, delta=result(converted))
    return result(converted)


def undo_state(db, tx, cid):
    row = access.conversion(tx, cid)
    require(not row["undone_at"], "REVISION_CONFLICT", "Conversion already removed")
    source_row, state = source(db, tx, row["source_type"], row["source_id"])
    try:
        current = target_hash(db, tx, row["target_type"], row["target_id"])
    except Problem as exc:
        if exc.status not in (404, 410):
            raise
        current = None
    relationships = service.targets(tx.conn, tx.lid, row["source_type"], row["source_id"])
    signed = proof(db, tx.conn, tx.library, "conversion_undo", {"id": cid, "revision": 1},
                   [result(row), state["edit_token"], relationships, current])
    return ({**signed, "can_recycle": current == row["target_hash"], "available": current is not None},
            row, source_row, relationships)


def processed_unchanged(tx, row, revision):
    previous = row["source_revision"]
    if previous == revision:
        return True
    history = tx.conn.execute(select(events.c.after_revision, events.c.delta).where(
        events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
        events.c.entity_type == "capture", events.c.entity_id == row["source_id"],
        events.c.after_revision > previous).order_by(events.c.after_revision))
    for current, delta in history:
        if current != previous + 1 or "fields" not in delta or "processed" in delta["fields"]:
            return False
        previous = current
    return previous == revision


def undo(db, tx, cid, cmd):
    snapshot, row, origin, related = undo_state(db, tx, cid)
    check(cmd, snapshot, cmd.expected_revision)
    sid, kind = row["source_id"], row["source_type"]
    other = [item for item in related if item["conversion_id"] != cid]
    line, values = None, {}
    if kind == "capture" and not other and processed_unchanged(tx, row, origin["revision"]):
        values["processed"] = row["processed_before"]
    if (row["check_source"] and not row["checked_before"]
            and not any(item["line_id"] == row["line_id"] for item in other)):
        line = next((item for item in inline.rows(tx.conn, tx.lid, kind, sid)
                     if item["line_id"] == row["line_id"] and item["block_id"] == row["block_id"]
                     and item["source_revision"] == origin["revision"] and item["checked"]), None)
    after = apply_source(tx, kind, sid, origin, line, values, row["checked_before"], "undo_conversion")
    tid = row["target_id"]
    if snapshot["can_recycle"]:
        if row["target_type"] == "task":
            tasks.transition(tx, tasks.find(tx.conn, tx.lid, tid), "delete")
        else:
            lifecycle.recycle(tx, tid, "note", cmd.model_copy(
                update={"expected_revision": str(row["target_revision"])}))
    tx.conn.execute(update(v).where(v.c.library_id == tx.lid, v.c.id == cid).values(undone_at=now()))
    tx.change("conversion", cid, 2, "delete")
    tx.event("conversion", cid, "undo", 1, 2, delta={"recycled": snapshot["can_recycle"]})
    return dict(conversion_id=cid, source_id=sid, source_revision=str(after), target_id=tid,
                recycled=snapshot["can_recycle"])


def register(app):
    db = app.state.db

    @app.post("/api/v1/conversions/preview")
    def review(request: Request, cmd: Preview):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            return response(request, preview(db, tx, cmd)[0], tx.epoch)

    @app.post("/api/v1/conversions")
    def create(request: Request, cmd: Confirm):
        return respond(request, transact(db, cmd, "POST /conversions", lambda tx: confirm(db, tx, cmd)))

    @app.get("/api/v1/conversions/{id}")
    def current(request: Request, id: str):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            return response(request, undo_state(db, tx, id)[0], tx.epoch)

    @app.post("/api/v1/conversions/{id}/undo")
    def remove(request: Request, id: str, cmd: Modify):
        return respond(request, transact(db, cmd, f"POST /conversions/{id}/undo",
                                         lambda tx: undo(db, tx, id, cmd)))
