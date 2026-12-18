"""共用清单与原快照凭据，结项确认时新增的成员也会使凭据失效。"""

from datetime import date
from typing import Literal
from fastapi import Request
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import select
from app.core.types import Expected, iso
from app.infrastructure.edit import proof, check
from app.infrastructure.schema import heads
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules import features
from app.modules.ai.history import readable
from app.modules.ai.schema import knowledge_cards as cards
from app.modules.catalog.schema import closure, folders
from app.modules.notes.schema import notes
from app.modules.resources.schema import clips, outcomes
from app.modules.tasks import dates, service as task_service
from app.modules.tasks.schema import tasks, task_links
from . import service
from .schema import areas, projects, project_links, relations, fields, values


class Edit(Expected):
    action: Literal[
        "create",
        "edit",
        "link",
        "milestone",
        "status",
        "upgrade",
        "undo",
        "relation",
        "complete",
        "field",
        "value",
    ]
    owner_type: Literal["project", "area"] = "project"
    id: str | None = None
    title: str = Field("", max_length=512)
    description: str = Field("", max_length=65536)
    next_step: str = Field("", max_length=512)
    start_date: date | None = None
    end_date: date | None = None
    status: str | None = None
    parent_id: str | None = None
    area_id: str | None = None
    card_id: str | None = None
    target_id: str | None = None
    kind: Literal["project", "area", "note", "task", "card", "clip", "delivery"] = "task"
    role: Literal["member", "reference"] = "member"
    relation: Literal["parent", "wait"] = "parent"
    transfer: bool = False
    remove: bool = False
    keep: bool = False
    reason: str | None = Field(None, max_length=4096)
    child_actions: dict[str, Literal["move", "detach"]] = {}
    field_type: Literal["text", "number", "boolean"] = "text"
    value: str | float | bool | None = None


def stamp(db, c, lib, seq):
    enabled = features.read(c, lib)[0]["projects_enabled"]["value"]
    return enabled, proof(
        db, c, lib, "projects", dict(id=lib["id"], revision=seq), {"enabled": enabled}
    )


def snapshot(db, c, task_id):
    lib = db.identity(c)
    lid = lib["id"]
    seq = c.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lid))
    enabled, token = stamp(db, c, lib, seq)

    def rows(table, *cols, where=True):
        return [
            dict(r)
            for r in c.execute(
                select(*(cols or [table]))
                .where(table.c.library_id == lid, where)
                .order_by(*([tasks.c.created_at, tasks.c.id] if table is tasks else []))
            ).mappings()
        ]

    blocked = (
        select(closure.c.descendant_id)
        .join(folders, folders.c.id == closure.c.ancestor_id)
        .where(closure.c.library_id == lid, folders.c.state != "active")
    )
    available = (notes.c.state == "active") & notes.c.folder_id.not_in(blocked)
    actions = rows(
        tasks,
        tasks.c.id,
        tasks.c.title,
        tasks.c.status,
        tasks.c.promoted_project_id,
        tasks.c.due_date,
        tasks.c.end_utc,
        tasks.c.cancelled_at,
        tasks.c.trashed_at,
        tasks.c.revision,
    )
    for row in actions:
        row["end_utc"] = iso(row["end_utc"])
    data = dict(
        proof=token,
        enabled=enabled,
        today=str(dates.Clock.read(c, lib).today),
        projects=rows(projects),
        areas=rows(areas),
        links=rows(project_links),
        relations=rows(relations),
        fields=rows(fields),
        values=rows(values),
        tasks=actions,
        notes=rows(notes, notes.c.id, notes.c.title, where=available),
        cards=rows(
            cards,
            cards.c.id,
            cards.c.title,
            where=(cards.c.kind == "project") & readable(cards, lib),
        ),
        clips=rows(clips, clips.c.id, clips.c.title, where=clips.c.archived.is_(False)),
        deliveries=rows(outcomes, outcomes.c.id, outcomes.c.title),
    )
    if task_id:
        task = task_service.find(c, lid, task_id)
        data["task"] = task_service.public(task)
        data["task"]["note_ids"] = list(
            c.scalars(
                select(task_links.c.note_id).where(
                    task_links.c.task_id == task_id, task_links.c.is_broken.is_(False)
                )
            )
        )
    for p in data["projects"]:
        p["completed_at"] = iso(p["completed_at"])
    return jsonable_encoder(data)


def register(app):
    db = app.state.db

    @app.get("/api/v1/projects")
    def listing(request: Request, task_id: str | None = None):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            return response(request, snapshot(db, c, task_id))

    @app.post("/api/v1/projects")
    def save(request: Request, cmd: Edit):
        def execute(tx):
            enabled, token = stamp(db, tx.conn, tx.library, tx.head["last_change_seq"])
            check(cmd, token, cmd.expected_revision)
            return service.execute(tx, cmd, enabled)

        return respond(request, transact(db, cmd, "POST /projects", execute))
