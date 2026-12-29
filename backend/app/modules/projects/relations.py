"""主归属、前置和层级各自独立。所有变更由库头锁串行化。"""

from collections import defaultdict
from itertools import batched

from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import now
from app.infrastructure.schema import id_key
from app.modules.reminders.service import sync
from app.modules.tasks.links import touch_tasks
from app.modules.tasks.read import OPEN_TASK, require_task
from app.modules.tasks.schema import tasks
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


def ancestry(target, pairs):
    graph = defaultdict(set)
    for src, dst in pairs:
        graph[src].add(dst)
    queue = [target]
    seen = set()
    while queue:
        node = queue.pop()
        if node not in seen:
            seen.add(node)
            queue.extend(parent for parent in graph.get(node, ()) if parent)
    return graph, seen


def acyclic(src, ancestors):
    require(src not in ancestors, "CYCLE", "Circular relationship")


def task_event(tx, old, action, fields=None):
    rev = old["revision"] + 1
    tx.change("task", old["id"], rev)
    tx.event("task", old["id"], action, rev - 1, rev, item=rev, delta=fields)
    return rev


def bump_task(tx, old, action, **fields):
    tx.conn.execute(
        update(tasks)
        .where(tasks.c.id == old["id"])
        .values(**fields, revision=old["revision"] + 1, updated_at=now())
    )
    if fields.get("promoted_project_id"):
        sync(tx, "task", {**old, **fields})
    return task_event(tx, old, action, fields)


def require_active(row):
    require(
        not row["promoted_project_id"] and not row["trashed_at"], "INACTIVE_TASK", "Inactive task"
    )
    return row


def relate(tx, src, target, kind, remove):
    query = select(
        tasks.c.id, tasks.c.revision, tasks.c.trashed_at, tasks.c.promoted_project_id,
        tasks.c.cancelled_at, tasks.c.completed_at,
    ).where(tasks.c.library_id == tx.lid, tasks.c.id.in_([src, target]))
    rows = {row["id"]: row for row in tx.conn.execute(query).mappings()}
    row = require_task(rows.get(id_key(src)))
    other = require_task(rows.get(id_key(target)))
    if remove:
        require_active(row)
        tx.conn.execute(delete(relations).filter_by(
            library_id=tx.lid, task_id=src, kind=kind, target_id=target,
        ))
        bump_task(tx, row, "unlink_" + kind)
    else:
        connect(tx, [(src, row)], target, other, kind)


def new_relations(tx, sources, target, other, kind):
    # All new edges point at the same target. An accepted source cannot be
    # reachable from it, so adding the edge does not change its ancestors.
    graph = None
    for src, row in sources:
        require_active(row)
        if graph is None:
            require(
                not other["promoted_project_id"] and not other["trashed_at"]
                and not other["cancelled_at"],
                "INACTIVE_TASK",
                "Inactive target",
            )
            pairs = select(relations.c.task_id, relations.c.target_id).where(
                relations.c.library_id == tx.lid, relations.c.kind == kind
            )
            graph, ancestors = ancestry(target, tx.conn.execute(pairs))
        parents = graph.get(src, ())
        if target in parents:
            continue
        acyclic(src, ancestors)
        if kind == "parent":
            require(not other["completed_at"], "INACTIVE_TASK", "Parent already completed")
            require(not parents, "HAS_PARENT", "Detach previous parent")
        yield src, row


def connect(tx, sources, target, other, kind):
    for batch in batched(new_relations(tx, sources, target, other, kind), 32):
        tx.conn.execute(relations.insert(), [
            dict(library_id=tx.lid, task_id=src, kind=kind, target_id=target)
            for src, _ in batch
        ])
        stamps = {}
        with tx.batch_log():
            for _, row in batch:
                stamps[row["id"]] = now()
                task_event(tx, row, "link_" + kind)
            touch_tasks(tx, stamps)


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
