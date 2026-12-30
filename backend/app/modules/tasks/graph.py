"""任务的父子、等待关系与完成约束。库头锁内按提交顺序检查并记账。"""

from collections import defaultdict
from functools import cache
from itertools import batched

from sqlalchemy import bindparam, case, delete, select, update

from app.core.errors import require
from app.core.types import now
from app.infrastructure.schema import id_key
from app.modules.projects.schema import relations
from app.modules.reminders import service as reminders
from .links import touch_tasks
from .read import OPEN_TASK, require_task
from .schema import tasks


NODE_FIELDS = (
    tasks.c.id, tasks.c.revision, tasks.c.trashed_at, tasks.c.promoted_project_id,
    tasks.c.cancelled_at, tasks.c.completed_at,
)


def open_children(lid, tid):
    return select(tasks.c.id).join(relations, relations.c.task_id == tasks.c.id).where(
        relations.c.library_id == lid, relations.c.target_id == tid, relations.c.kind == "parent",
        tasks.c.library_id == lid, OPEN_TASK,
    )


@cache
def _blockers(finishing, check_wait):
    lid, tid = bindparam("lid"), bindparam("tid")
    failures = []
    if finishing:
        failures.append((open_children(lid, tid).limit(1).scalar_subquery() != "", "child"))
    if check_wait:
        # Even a cancelled prerequisite needs an explanation until it is complete.
        waiting = select(tasks.c.id).join(relations, relations.c.target_id == tasks.c.id).where(
            relations.c.library_id == lid, relations.c.kind == "wait", relations.c.task_id == tid,
            tasks.c.library_id == lid, tasks.c.completed_at.is_(None),
        ).limit(1).scalar_subquery()
        failures.append((waiting != "", "wait"))
    return select(case(*failures)) if failures else None


def check_blockers(tx, tid, finishing, reason=None):
    query = _blockers(finishing, not (reason and reason.strip()))
    if query is None:
        return
    failure = tx.conn.scalar(query, {"lid": tx.lid, "tid": tid})
    require(failure != "child", "OPEN_CHILDREN", "Finish or detach subtasks first")
    require(failure != "wait", "BLOCKED_TASK", "Explain why you can continue")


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
        reminders.sync(tx, "task", {**old, **fields})
    task_event(tx, old, action, fields)


def require_active(row):
    require(
        not row["promoted_project_id"] and not row["trashed_at"], "INACTIVE_TASK", "Inactive task"
    )
    return row


def unlink(tx, sources, target, kind):
    tx.conn.execute(delete(relations).where(
        relations.c.library_id == tx.lid, relations.c.kind == kind,
        relations.c.target_id == target, relations.c.task_id.in_(sources),
    ))


def relate(tx, src, target, kind, remove):
    query = select(*NODE_FIELDS).where(tasks.c.library_id == tx.lid, tasks.c.id.in_([src, target]))
    rows = {row["id"]: row for row in tx.conn.execute(query).mappings()}
    row = require_task(rows.get(id_key(src)))
    other = require_task(rows.get(id_key(target)))
    if remove:
        require_active(row)
        unlink(tx, [src], target, kind)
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
