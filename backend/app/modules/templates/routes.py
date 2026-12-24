"""模板发布与批量实例化。正文不参与任务提取。"""

from datetime import date
from typing import Literal
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import Input, Expected, now, uid, name_parts
from app.infrastructure.edit import proof, check, note_proof
from app.infrastructure.schema import heads
from app.infrastructure.uow import transact
from app.main import respond, response
from app.modules import features
from app.modules.catalog.schema import folders, closure
from app.modules.catalog.service import folder
from app.modules.notes import service as notes
from app.modules.notes.routes import New as NewNote, Save
from app.modules.projects import service as projects
from app.modules.projects.relations import attach
from app.modules.projects.routes import Edit
from app.modules.tasks import service as tasks
from app.modules.tasks.dates import Clock
from app.modules.tasks.routes import New as NewTask
from .schema import templates as t


class Step(Input):
    title: str = Field(min_length=1, max_length=512)
    offset: int = Field(default=0, ge=-3650, le=3650)
    day: date | None = None


class Definition(Expected):
    action: Literal["publish", "apply"]
    id: str | None = None
    kind: Literal["project", "note", "task", "area"]
    title: str = Field(min_length=1, max_length=512)
    body: str = Field("", max_length=65536)
    folder_id: str | None = None
    start: date | None = None
    end: date | None = None
    steps: list[Step] = Field(default_factory=list, max_length=100)
    note_id: str | None = None
    note_revision: str | None = None
    note_token: str | None = None
    replace: bool = False


def stamp(db, c, lib, seq):
    settings = features.read(c, lib)[0]
    require(settings["templates_enabled"]["value"], "FEATURE_DISABLED", "Templates disabled", 403)
    return proof(db, c, lib, "templates", dict(id=lib["id"], revision=seq), {})


def publish(tx, cmd, original):
    name = name_parts(cmd.title, 512)[0]
    others = select(t.c.title, t.c.folder_id).where(
        t.c.library_id == tx.lid, t.c.kind == cmd.kind, t.c.id != cmd.id
    )
    for row in tx.conn.execute(others):
        require(row.title.casefold() != name.casefold(), "NAME_CONFLICT", "Template already exists")
        require(
            not cmd.folder_id or row.folder_id != cmd.folder_id,
            "BINDING_CONFLICT",
            "Folder already bound",
        )
    if cmd.folder_id:
        folder(tx.conn, tx.lid, cmd.folder_id)
    revision = original["revision"] + 1 if original else 1
    data = dict(
        title=name,
        body=cmd.body,
        folder_id=cmd.folder_id,
        revision=revision,
        updated_at=now(),
        steps=[dict(title=name_parts(s.title, 512)[0], offset=s.offset) for s in cmd.steps],
    )
    id = cmd.id or uid()
    if original:
        tx.conn.execute(update(t).where(t.c.id == id).values(**data))
    else:
        tx.conn.execute(t.insert().values(library_id=tx.lid, id=id, kind=cmd.kind, **data))
    tx.change("template", id, revision)
    tx.event("template", id, "publish", revision - 1 or None, revision)
    return {"id": id, "revision": revision}


def apply(db, tx, cmd):
    title = name_parts(cmd.title, 512)[0]
    base = dict(operation_id=tx.operation_id, library_id=tx.lid, library_epoch=tx.epoch)
    if cmd.kind == "note":
        if not cmd.note_id:
            return notes.create(
                tx, NewNote(**base, title=title, markdown=cmd.body, folder_id=cmd.folder_id)
            )
        row = notes.get(tx.conn, tx.lid, cmd.note_id)
        check(
            cmd.model_copy(update={"edit_token": cmd.note_token}),
            note_proof(db, tx.conn, tx.library, row),
            cmd.note_revision,
        )
        if cmd.replace:
            notes.snapshot_version(tx, row, tx.operation_id, "protected")
        text = (
            cmd.body if cmd.replace or not row["markdown"] else row["markdown"] + "\n\n" + cmd.body
        )
        notes.save(
            tx,
            cmd.note_id,
            Save(
                **base,
                writer_id=uid(),
                client_seq="1",
                base_revision=cmd.note_revision,
                base_content_hash=row["content_hash"],
                save_kind="auto",
                title=row["title"],
                markdown=text,
            ),
        )
        return {"id": cmd.note_id}
    if cmd.kind == "task":
        return tasks.save(
            tx,
            NewTask(
                **base,
                title=title,
                description=cmd.body,
                plan_kind="day" if cmd.start else "none",
                plan_start=cmd.start,
            ),
        )
    require(
        features.read(tx.conn, tx.library)[0]["projects_enabled"]["value"],
        "FEATURE_DISABLED",
        "Projects disabled",
        403,
    )
    pid = projects.create(
        tx,
        Edit(
            **base,
            action="create",
            owner_type=cmd.kind,
            title=title,
            description=cmd.body,
            start_date=cmd.start,
            end_date=cmd.end,
            expected_revision=cmd.expected_revision,
        ),
    )
    for step in cmd.steps:
        require(step.day and 1000 <= step.day.year < 9999, "INVALID_INPUT", "Check task date", 422)
        task = tasks.save(
            tx, NewTask(**base, title=step.title, plan_kind="day", plan_start=step.day)
        )
        attach(tx, "project", pid, "task", task["id"])
    return {"id": pid, "count": len(cmd.steps)}


def register(app):
    db = app.state.db

    @app.get("/api/v1/templates")
    def listing(request: Request, folder_id: str | None = None, binding_only: bool = False):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            lib = db.identity(c)
            lid = lib["id"]
            seq = c.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lid))
            token = stamp(db, c, lib, seq)
            nearest = None
            if folder_id:
                folder(c, lid, folder_id)
                nearest = c.scalar(
                    select(t.c.id)
                    .join(closure, t.c.folder_id == closure.c.ancestor_id)
                    .where(
                        t.c.library_id == lid,
                        closure.c.library_id == lid,
                        closure.c.descendant_id == folder_id,
                        t.c.kind == "note",
                    )
                    .order_by(closure.c.depth)
                    .limit(1)
                )
            if binding_only:
                return response(request, {"nearest": nearest})
            blocked = (
                select(closure.c.descendant_id)
                .join(folders, folders.c.id == closure.c.ancestor_id)
                .where(closure.c.library_id == lid, folders.c.state != "active")
            )
            choices = [
                dict(id=r.id, name=r.name, parent_id=r.parent_id)
                for r in c.execute(
                    select(folders)
                    .where(
                        folders.c.library_id == lid,
                        folders.c.state == "active",
                        folders.c.id.not_in(blocked),
                    )
                    .order_by(folders.c.name)
                )
            ]
            items = [
                {key: v for key, v in row.items() if key != "updated_at"}
                for row in c.execute(
                    select(t).where(t.c.library_id == lid).order_by(t.c.updated_at.desc())
                ).mappings()
            ]
            return response(
                request,
                dict(
                    items=items,
                    folders=choices,
                    proof=token,
                    nearest=nearest,
                    today=str(Clock.read(c, lib).today),
                ),
            )

    @app.post("/api/v1/templates")
    def save(request: Request, cmd: Definition):
        def action(tx):
            check(
                cmd,
                stamp(db, tx.conn, tx.library, tx.head["last_change_seq"]),
                cmd.expected_revision,
            )
            require(
                not cmd.steps or cmd.kind == "project", "INVALID_INPUT", "Unexpected tasks", 422
            )
            row = None
            if cmd.id:
                row = (
                    tx.conn.execute(
                        select(t).where(
                            t.c.library_id == tx.lid, t.c.id == cmd.id, t.c.kind == cmd.kind
                        )
                    )
                    .mappings()
                    .first()
                )
                require(row, "NOT_FOUND", "Template unavailable", 404)
            if cmd.action == "publish":
                return publish(tx, cmd, row)
            result = apply(db, tx, cmd)
            if row:
                tx.event(
                    "template",
                    cmd.id,
                    "apply",
                    row["revision"],
                    row["revision"],
                    delta={"target_id": result["id"], "kind": cmd.kind},
                )
            return result

        return respond(request, transact(db, cmd, "POST /templates", action))
