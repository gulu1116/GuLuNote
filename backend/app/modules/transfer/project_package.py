"""便携包只携带显式项目成员。导入按清单映射，默认不生成任务。"""

import hmac
from typing import Literal
from pydantic import Field, ValidationError
from sqlalchemy import select

from app.core.errors import require
from app.core.types import Input, canonical
from app.modules.captures.access import permit
from app.modules.captures.models import Id
from app.modules.notes.schema import notes
from app.modules.projects import relations
from app.modules.projects.schema import project_links as edges, projects
from app.modules.tasks import service
from app.modules.tasks.routes import New
from app.modules.tasks.schema import tasks, task_links


class Task(Input):
    id: Id
    title: str = Field(min_length=1, max_length=512)
    description: str = Field(max_length=65536)
    revision: int = Field(gt=0)
    status: Literal["Doing", "Todo", "Done"]
    notes: list[Id]


class Bundle(Input):
    id: Id
    library_id: Id
    revision: int = Field(gt=0)
    signature: str
    title: str = Field(min_length=1, max_length=512)
    description: str = Field(max_length=65536)
    next_step: str = Field(max_length=512)
    tasks: list[Task] = Field(max_length=1000)
    notes: list[Id] = Field(max_length=10000)


def signature(db, tx, pid, revision):
    key = (db.config.root / "secrets/session.key").read_bytes()
    return hmac.digest(
        key, canonical(["project-export", tx.lid, tx.epoch, pid, revision]).encode(), "sha256"
    ).hex()


def snapshot(db, tx, pid):
    permit(tx, "projects")
    project = relations.subject(tx, "project", pid)

    def members(kind):
        return select(edges.c.target_id).where(
            edges.c.library_id == tx.lid,
            edges.c.owner_type == "project",
            edges.c.owner_id == pid,
            edges.c.kind == kind,
            edges.c.role == "member",
        )

    ids = set(
        tx.conn.scalars(
            select(notes.c.id).where(
                notes.c.library_id == tx.lid,
                notes.c.state == "active",
                notes.c.id.in_(members("note")),
            )
        )
    )
    links = {}
    for tid, nid in tx.conn.execute(
        select(task_links.c.task_id, task_links.c.note_id).where(
            task_links.c.note_id.in_(ids),
            task_links.c.task_id.in_(members("task")),
            task_links.c.is_broken.is_(False),
        )
    ):
        links.setdefault(tid, []).append(nid)
    rows = tx.conn.execute(
        select(
            tasks.c.id, tasks.c.title, tasks.c.description, tasks.c.status, tasks.c.revision
        ).where(
            tasks.c.library_id == tx.lid,
            tasks.c.id.in_(members("task")),
            tasks.c.trashed_at.is_(None),
            tasks.c.cancelled_at.is_(None),
            tasks.c.promoted_project_id.is_(None),
        )
    ).mappings()
    info = {
        key: project[key]
        for key in ("id", "library_id", "title", "description", "revision", "next_step")
    }
    info.update(
        tasks=[dict(r, notes=links.get(r["id"], [])) for r in rows],
        notes=sorted(ids),
        signature=signature(db, tx, pid, project["revision"]),
    )
    validate(info, ids)
    return info


def validate(data, ids):
    try:
        bundle = Bundle.model_validate(data)
    except ValidationError:
        require(False, "INVALID_ARCHIVE", "项目条目无效或超过交换上限", 422)
    require(
        set(bundle.notes) == set(ids)
        and len(bundle.notes) == len(ids)
        and len({task.id for task in bundle.tasks}) == len(bundle.tasks)
        and all(set(t.notes) <= set(ids) for t in bundle.tasks),
        "INVALID_ARCHIVE",
        "项目映射不完整",
        422,
    )
    return bundle


def can_update(db, tx, bundle):
    return (
        bundle.library_id == tx.lid
        and hmac.compare_digest(
            bundle.signature.encode(), signature(db, tx, bundle.id, bundle.revision).encode()
        )
        and tx.conn.scalar(
            select(projects.c.revision).where(
                projects.c.library_id == tx.lid, projects.c.id == bundle.id
            )
        )
        == bundle.revision
    )


def apply(db, tx, data, mapping, mode):
    from app.modules.projects.routes import Edit
    from app.modules.projects.service import create

    permit(tx, "projects")
    b = validate(data, mapping)
    detail = dict(title=b.title, description=b.description, next_step=b.next_step)
    if mode == "update":
        require(can_update(db, tx, b), "REVISION_CONFLICT", "项目已改变，请重新预览")
        require(b.title.strip(), "INVALID_INPUT", "项目标题不能为空", 422)
        relations.modify(tx, "project", relations.subject(tx, "project", b.id), "edit", **detail)
        return b.id
    pid = create(
        tx,
        Edit(
            **detail,
            operation_id=tx.operation_id,
            library_epoch=tx.epoch,
            expected_revision="0",
            action="create",
        ),
    )
    for nid in mapping.values():
        relations.attach(tx, "project", pid, "note", nid)
    for item in b.tasks:
        require(item.title.strip(), "INVALID_INPUT", "任务标题不能为空", 422)
        result = service.save(
            tx,
            New(
                operation_id=tx.operation_id,
                library_epoch=tx.epoch,
                title=item.title,
                description=item.description,
                status="Todo" if item.status == "Done" else item.status,
                note_ids=[mapping[n] for n in item.notes],
            ),
        )
        relations.attach(tx, "project", pid, "task", result["id"])
    return pid
