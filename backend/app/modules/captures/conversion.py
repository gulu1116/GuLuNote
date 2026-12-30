"""转化只调用现有笔记、任务和项目写服务。预览与撤销均绑定当次源和关系。"""

from datetime import UTC, date
import hmac
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Request
from markdown_it import MarkdownIt
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import select, update

from app.core.errors import Problem, require
from app.core.types import Id, Input, digest, iso, now, uid
from app.infrastructure.edit import check, check_preview
from app.modules.notes.proofs import note_proof
from app.modules.tasks.links import task_proof
from app.infrastructure.schema import events
from app.infrastructure.uow import locked_library
from app.http import response, write_command
from app.modules.assets.schema import assets, refs
from app.modules.assets.service import intact_original
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, tags
from app.modules.notes import editing, impact, lifecycle, service as notes
from app.modules.notes.document_parser import TEMPLATES, linked_assets
from app.modules.notes.commands import NoteDraft
from app.modules.properties import NoteType
from app.modules.tasks import service as tasks
from app.modules.tasks.read import find
from app.modules.tasks.commands import TaskDraft
from app.modules.transfer.links import rewrite

from . import access, diary, inline, service, queries
from .models import Modify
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
    target_type: Literal["task", "note", "project"]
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


def source(tx, kind, sid):
    if kind == "capture":
        access.permit(tx, "capture")
        return queries.source(tx, sid)
    access.permit(tx, "inline_todos")
    row = notes.get(tx.conn, tx.lid, sid)
    require(not row["archived_at"] and not TEMPLATES.intersection(
        inline.path_of(tx.conn, tx.lid, row["folder_id"]).split("/")),
        "NOT_FOUND", "Source unavailable", 404)
    links = queries.targets(tx.conn, tx.lid, kind, [sid])
    return row, queries.note_origins(tx, [row], links)[0]


def line_markdown(text, markdown):
    # 引用式图片的定义可在行外，仅解析本行实际使用的原件地址，不拷贝定义段。
    if "[" not in text or "]:" not in markdown or "asset:" not in markdown:
        return text
    parser = MarkdownIt("commonmark", {"html": False, "store_labels": True})
    env = {}
    parser.parse(markdown, env)
    definitions = {}
    for child in parser.parseInline(text, env)[0].children or []:
        label = child.meta.get("label")
        href = child.attrGet("src") or child.attrGet("href") or ""
        if label and href.startswith("asset:"):
            definitions[label] = href
    return text + "".join(f"\n\n[{label}]: {href}" for label, href in definitions.items())


def line_content(db, tx, kind, sid, markdown, line):
    # 摘录来自已核对的原行。整篇附件清单不能充当这行的引用清单。
    body = line_markdown(line["excerpt"], markdown)
    ids = linked_assets(body)
    if not ids:
        return body, []
    if kind == "note":
        owner = (assets.c.owner_note_id == sid) & assets.c.capture_id.is_(None)
        kind = "current"
    else:
        owner = (assets.c.capture_id == sid) & assets.c.owner_note_id.is_(None)
    originals = tx.conn.execute(select(assets).join(refs, refs.c.asset_id == assets.c.id).where(
        assets.c.library_id == tx.lid, assets.c.id.in_(ids), assets.c.state == "ready", owner,
        refs.c.ref_kind == kind, refs.c.ref_owner_id == sid,
    ).order_by(assets.c.id)).mappings().all()
    require(len(originals) == len(ids) and all(intact_original(db.asset_root, a) for a in originals),
            "ASSET_NOT_READY", "Check the selected line's original attachments", 422)
    linked = [dict(id=a["id"], name=a["original_name"], mime=a["mime"], sha256=a["sha256"],
                   size=a["bytes"]) for a in originals]
    # 目标使用需复核原属主读取权限的下载链接，不能将原件登记为目标自有。
    body = rewrite(body, {"asset:" + aid: f"/api/v1/assets/{aid}/download" for aid in ids})
    require(not linked_assets(body), "ASSET_NOT_READY", "Check the attachment link", 422)
    return body, linked


def preview(db, tx, cmd):
    row, state = source(tx, cmd.source_type, cmd.source_id)
    check(cmd, state, cmd.expected_revision)
    if cmd.line_id and cmd.source_type == "capture":
        access.permit(tx, "inline_todos")
    line = inline.verified_line(tx.conn, tx.lid, cmd.source_type, cmd.source_id,
                                row["revision"], state["markdown"], cmd)
    require(sorted(cmd.asset_ids) == sorted(a["id"] for a in state["assets"]),
            "PREVIEW_CHANGED", "Recheck the attachments")
    existing = next((r for r in state["targets"] if r["line_id"] == cmd.line_id), None)
    if existing and not cmd.another:
        access.target(tx, existing["target_type"], existing["target_id"])
    fields = cmd.fields
    body, linked = state["markdown"], state["assets"]
    if line:
        body, linked = line_content(db, tx, cmd.source_type, cmd.source_id, body, line)
    title = fields.title
    if title is None:
        title = line["excerpt"] if line else next((s for s in body.splitlines() if s.strip()), "")
        if not title.strip() and not line and linked:
            at = row["captured_at"].replace(tzinfo=UTC).astimezone(ZoneInfo(row["timezone"]))
            title = f"图片记录 · {at:%Y-%m-%d %H:%M}"
    require(0 < len(title.strip()) <= 512, "INVALID_INPUT", "Check the title length", 422)
    dependencies = {"tree": tx.head["tree_revision"], "timezone": tx.library["timezone"]}
    if cmd.target_type == "project":
        access.permit(tx, "projects")
        require(cmd.source_type=="capture" and not line and len(body)<=60000
                and fields.model_fields_set <= {"title"},
                "INVALID_INPUT", "请选择整条速记并核对标题", 422)
    elif cmd.target_type == "task":
        require(not fields.folder_id and not fields.note_type and not fields.tag_ids,
                "INVALID_INPUT", "Check task fields", 422)
        revisions = notes.visible_revisions(tx.conn, tx.lid, fields.note_ids)
        # Resolve missing entries in request order to preserve the original error.
        dependencies["linked"] = [
            revisions[nid] if nid in revisions else notes.get(tx.conn, tx.lid, nid, body=False)["revision"]
            for nid in fields.note_ids
        ]
    else:
        require(not fields.note_ids and not fields.start_at and not fields.end_at
                and not fields.plan_start and fields.plan_kind == "none", "INVALID_INPUT",
                "Check note fields", 422)
        if fields.folder_id:
            dependencies["folder"] = catalog.folder(tx.conn, tx.lid, fields.folder_id, folders.c.revision)["revision"]
        selected = tx.conn.execute(select(tags.c.id, tags.c.name).where(
            tags.c.library_id == tx.lid, tags.c.id.in_(fields.tag_ids)).order_by(tags.c.id)) if fields.tag_ids else ()
        dependencies["tags"] = [list(r) for r in selected]
        require(len(dependencies["tags"]) == len(fields.tag_ids), "INVALID_INPUT", "Check tags", 422)
    inputs = cmd.model_dump(mode="json", exclude={"operation_id", "preview_token"}, exclude_unset=True)
    sign = tx.sign("conversion_preview", state,
                 [inputs, dependencies, state["targets"], body, linked, title])
    result = dict(title=title.strip(), markdown=body, assets=linked,
                  existing=existing if not cmd.another else None, preview_token=sign["edit_token"])
    return result, row, line


def _task(tx, fields, title, body):
    draft = TaskDraft(title=title, description=body, note_ids=fields.note_ids,
                      plan_kind=fields.plan_kind, plan_start=fields.plan_start,
                      start_at=fields.start_at, end_at=fields.end_at)
    # Both conversion and handoff have already checked the linked notes under this lock.
    return tasks.save(tx, draft, checked_notes=fields.note_ids)


def new_target(tx, cmd, view):
    body = view["markdown"]
    if not cmd.line_id:
        for asset in view["assets"]:
            body += f"\n\n[附件 · {asset['name']}](/api/v1/assets/{asset['id']}/download)"
    f = cmd.fields
    if cmd.target_type == "project":
        from app.modules.projects.commands import ProjectChange
        from app.modules.projects.service import create
        require(len(body)<=65536, "INVALID_INPUT", "项目说明过长",422)
        pid = create(tx, ProjectChange(action="create", title=view["title"], description=body))
        return {"id":pid, "revision":"1"}
    if cmd.target_type == "task":
        return _task(tx, f, view["title"], body)
    result = notes.create(tx, NoteDraft(title=view["title"], markdown=body,
                                      folder_id=f.folder_id))
    if f.note_type or f.tag_ids:
        # The locked preview verified these tags. A fresh note has no type or tags yet.
        initial = {**result, "note_type": None, "tag_ids": []}
        result.update(editing.amend(tx, initial, {"note_type": f.note_type}, set(f.tag_ids), set()))
    return result


def target_hash(tx, kind, tid):
    row = access.target(tx, kind, tid)
    if kind == "project":
        return digest([tid, row["revision"]])
    if kind == "task":
        return task_proof(tx.conn, tx.lid, row, tx.sign)["state_hash"]
    # 引用方可独立修改，目标修订相同不足以证明仍可回收。
    linked = list(tx.conn.scalars(select(captures.c.capture_id).where(
        captures.c.library_id == tx.lid, captures.c.source_id == tid).order_by(captures.c.capture_id)))
    derived = list(tx.conn.scalars(select(v.c.id).where(v.c.library_id == tx.lid,
        v.c.source_type == "note", v.c.source_id == tid, v.c.undone_at.is_(None)).order_by(v.c.id)))
    scope = impact.Scope.note(tid, row["revision"])
    signature, _ = impact.evaluate(tx, [scope])[tid]
    return digest([note_proof(tx, notes.public(row))["state_hash"],
                   signature, linked, derived])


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
    target = new_target(tx, cmd, view)
    return _record(tx, cmd.source_type, row, line, cmd.target_type, target, view["assets"],
                   check_source=cmd.check_source)


def handoff(db, tx, note, line, title, day):
    """Use the source and checkbox verified by this handoff, without toggling the note."""
    body, linked = line_content(db, tx, "note", note["id"], note["markdown"], line)
    fields = Fields(note_ids=[note["id"]], plan_kind="day" if day else "none", plan_start=day)
    # Every conversion needs a unique operation. The enclosing handoff has one receipt.
    operation = tx.operation_id
    tx.operation_id = uid()
    try:
        target = _task(tx, fields, title.strip(), body)
        return _record(tx, "note", note, line, "task", target, linked, check_source=False)["target_id"]
    finally:
        tx.operation_id = operation


def _record(tx, kind, row, line, target_type, target, linked, *, check_source):
    sid = row["capture_id" if kind == "capture" else "id"]
    cid = uid()
    converted = dict(id=cid, operation_id=tx.operation_id, library_id=tx.lid,
                     source_type=kind, source_id=sid,
                     source_before=row["revision"], processed_before=row.get("processed"),
                     block_id=line and line["block_id"], line_id=line and line["line_id"],
                     checked_before=line and line["checked"],
                     check_source=bool(line and check_source), target_type=target_type,
                     target_id=target["id"], target_revision=int(target["revision"]), created_at=now())
    converted["source_revision"] = apply_source(
        tx, kind, sid, row, line, {"processed": True}, True if check_source else None, "convert")
    converted["target_hash"] = target_hash(tx, target_type, target["id"])
    tx.conn.execute(v.insert().values(**converted))
    for asset in linked:
        tx.conn.execute(refs.insert().values(asset_id=asset["id"], ref_kind="conversion", ref_owner_id=cid))
    tx.change("conversion", cid, 1)
    tx.event("conversion", cid, "create", None, 1, delta=result(converted))
    return result(converted)


def undo_state(tx, cid):
    row = access.conversion(tx, cid)
    require(not row["undone_at"], "REVISION_CONFLICT", "Conversion already removed")
    source_row, state = source(tx, row["source_type"], row["source_id"])
    try:
        current = target_hash(tx, row["target_type"], row["target_id"])
    except Problem as exc:
        if exc.status not in (404, 410):
            raise
        current = None
    relationships = state["targets"]
    signed = tx.sign("conversion_undo", {"id": cid, "revision": 1},
                   [result(row), state["edit_token"], relationships, current])
    return ({**signed, "can_recycle": row["target_type"] != "project" and current == row["target_hash"], "available": current is not None},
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


def undo(tx, cid, cmd):
    snapshot, row, origin, related = undo_state(tx, cid)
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
            tasks.transition(tx, find(tx.conn, tx.lid, tid), "delete")
        else:
            scope = impact.load(tx, "note", tid, recycling=True)
            require(scope.revision == int(row["target_revision"]), "REVISION_CONFLICT", "对象已变化，请刷新")
            lifecycle.recycle(tx, scope)
    tx.conn.execute(update(v).where(v.c.library_id == tx.lid, v.c.id == cid).values(undone_at=now()))
    tx.change("conversion", cid, 2, "delete")
    tx.event("conversion", cid, "undo", 1, 2, delta={"recycled": snapshot["can_recycle"]})
    return dict(conversion_id=cid, source_id=sid, source_revision=str(after), target_id=tid,
                recycled=snapshot["can_recycle"])


def register(app):
    db = app.state.db

    @app.post("/api/v1/conversions/preview")
    def review(request: Request, cmd: Preview):
        with locked_library(db) as tx:
            check_preview(tx, cmd)
            return response(request, preview(db, tx, cmd)[0], tx.epoch)

    @app.post("/api/v1/conversions")
    def create(request: Request, cmd: Confirm):
        return write_command(request, cmd, lambda tx: confirm(db, tx, cmd))

    @app.get("/api/v1/conversions/{id}")
    def current(request: Request, id: str):
        with locked_library(db) as tx:
            return response(request, undo_state(tx, id)[0], tx.epoch)

    @app.post("/api/v1/conversions/{id}/undo")
    def remove(request: Request, id: str, cmd: Modify):
        return write_command(request, cmd, lambda tx: undo(tx, id, cmd))
