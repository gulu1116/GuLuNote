"""主归属、前置和层级各自独立。所有变更由库头锁串行化。"""

from collections import defaultdict
from sqlalchemy import select, delete, update
from app.core.errors import require
from app.core.types import now
from app.modules.reminders.service import sync
from app.modules.tasks.schema import tasks
from app.modules.tasks.read import OPEN_TASK, find
from .schema import relations, projects, areas, project_links as links


def check_blockers(tx, tid, finishing, reason=None):
    if finishing:
        require(
            not tx.conn.scalar(open_children(tx, tid).limit(1)),
            "OPEN_CHILDREN",
            "Finish or detach subtasks first",
        )
    waiting = select(relations.c.target_id).where(
        relations.c.library_id == tx.lid, relations.c.kind == "wait", relations.c.task_id == tid
    )
    require(
        (reason and reason.strip())
        or not tx.conn.scalar(
            select(tasks.c.id)
            .where(
                tasks.c.library_id == tx.lid,
                tasks.c.id.in_(waiting),
                tasks.c.completed_at.is_(None),
            )
            .limit(1)
        ),
        "BLOCKED_TASK",
        "Explain why you can continue",
    )


def open_children(tx, tid):
    children = select(relations.c.task_id).where(
        relations.c.library_id == tx.lid, relations.c.target_id == tid, relations.c.kind == "parent"
    )
    return select(tasks.c.id).where(
        tasks.c.library_id == tx.lid, tasks.c.id.in_(children), OPEN_TASK
    )


def acyclic(src, dst, pairs):
    graph = defaultdict(set)
    for a, b in pairs:
        if b:
            graph[a].add(b)
    queue = [dst]
    seen = set()
    while queue:
        node = queue.pop()
        require(node != src, "CYCLE", "Circular relationship")
        if node not in seen:
            seen.add(node)
            queue.extend(graph[node])


def bump_task(tx, old, action, **fields):
    rev = old["revision"] + 1
    tx.conn.execute(
        update(tasks)
        .where(tasks.c.id == old["id"])
        .values(**fields, revision=rev, updated_at=now())
    )
    if fields.get("promoted_project_id"):
        sync(tx, "task", {**old, **fields})
    tx.change("task", old["id"], rev)
    tx.event("task", old["id"], action, rev - 1, rev, item=rev, delta=fields)
    return rev


def require_active(row):
    require(
        not row["promoted_project_id"] and not row["trashed_at"], "INACTIVE_TASK", "Inactive task"
    )
    return row


def relate(tx, src, target, kind, remove):
    state = (tasks.c.trashed_at, tasks.c.promoted_project_id)
    row = find(tx.conn, tx.lid, src, *state, tasks.c.id, tasks.c.revision)
    other = find(tx.conn, tx.lid, target, *state, tasks.c.cancelled_at, tasks.c.completed_at)
    require_active(row)
    key = dict(library_id=tx.lid, task_id=src, kind=kind, target_id=target)
    if remove:
        tx.conn.execute(delete(relations).filter_by(**key))
    else:
        require(
            not other["promoted_project_id"]
            and not other["trashed_at"]
            and not other["cancelled_at"],
            "INACTIVE_TASK",
            "Inactive target",
        )
        edges = tx.conn.execute(
            select(relations.c.task_id, relations.c.target_id).where(
                relations.c.library_id == tx.lid, relations.c.kind == kind
            )
        ).all()
        if (src, target) in edges:
            return
        acyclic(src, target, edges)
        if kind == "parent":
            require(not other["completed_at"], "INACTIVE_TASK", "Parent already completed")
            require(not any(a == src for a, _ in edges), "HAS_PARENT", "Detach previous parent")
        tx.conn.execute(relations.insert().values(**key))
    bump_task(tx, row, ("unlink_" if remove else "link_") + kind)


def subject(tx, kind, id, *fields):
    table = areas if kind == "area" else projects
    query = select(*(table.c[name] for name in fields)) if fields else select(table)
    result = tx.conn.execute(query.where(table.c.library_id == tx.lid, table.c.id == id))
    item = result.mappings().first()
    require(item, "NOT_FOUND", "Subject not found", 404)
    return item


def modify(tx, kind, old, action, **fields):
    table = areas if kind == "area" else projects
    rev = old["revision"] + 1
    tx.conn.execute(
        update(table)
        .where(table.c.id == old["id"])
        .values(**fields, revision=rev, updated_at=now())
    )
    if kind == "project" and action != "reminders":
        sync(tx, "project", {**old, **fields, "revision": rev})
    tx.change(kind, old["id"], rev)
    tx.event(
        kind,
        old["id"],
        action,
        rev - 1,
        rev,
        item=rev,
        delta={"status": fields.get("status", old["status"])},
    )


def task_members(lid):
    return (
        (links.c.library_id == lid)
        & (links.c.owner_type == "project")
        & (links.c.kind == "task")
        & (links.c.role == "member")
    )


def primary(tx, tid):
    return select(links.c.owner_id).where(task_members(tx.lid), links.c.target_id == tid).limit(1)


def task_owners(tx, query):
    owner = primary(tx, tasks.c.id).scalar_subquery()
    rows = tx.conn.execute(query.add_columns(tasks.c.revision, owner.label("owner")))
    return {row["id"]: row for row in rows.mappings()}


def attach(tx, owner, id, kind, target, role="member", remove=False, transfer=False, *, previous=...):
    key = dict(library_id=tx.lid, owner_type=owner, owner_id=id, kind=kind, target_id=target)
    if owner == "project" and kind == "task" and not remove and role == "member":
        prev = tx.conn.scalar(primary(tx, target)) if previous is ... else previous
        if prev and prev != id:
            require(transfer, "TRANSFER_REQUIRED", "Confirm transfer")
            attach(tx, "project", prev, "task", target, remove=True)
            modify(tx, "project", subject(tx, "project", prev), "transfer")
    tx.conn.execute(delete(links).filter_by(**key))
    if not remove:
        tx.conn.execute(links.insert().values(**key, role=role))
