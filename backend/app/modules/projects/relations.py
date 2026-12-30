"""项目和领域的修订、主归属与移交。所有变更由库头锁串行化。"""

from itertools import batched

from sqlalchemy import case, delete, select, tuple_, update
from sqlalchemy.dialects.mysql import insert

from app.core.errors import require
from app.core.types import now
from app.infrastructure.db import row_dicts
from app.infrastructure.schema import id_key
from app.modules.reminders import service as reminders
from app.modules.tasks.graph import task_event
from app.modules.tasks.links import touch_tasks
from app.modules.tasks.read import require_task
from app.modules.tasks.schema import tasks
from .schema import projects, areas, project_links as links


CLOSED = ("Done", "Cancelled")


def subject(tx, kind, id, *fields):
    table = areas if kind == "area" else projects
    query = select(*(table.c[name] for name in fields)) if fields else select(table)
    result = tx.conn.execute(query.where(table.c.library_id == tx.lid, table.c.id == id))
    return require_subject(result.mappings().first())


def require_subject(item):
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
        reminders.sync(tx, "project", {**old, **fields, "revision": rev})
    subject_event(tx, kind, old["id"], action, rev, fields.get("status", old["status"]))


def subject_event(tx, kind, id, action, rev, status):
    tx.change(kind, id, rev)
    tx.event(kind, id, action, rev - 1, rev, item=rev, delta={"status": status})


def task_members(lid):
    return (
        (links.c.library_id == lid)
        & (links.c.owner_type == "project")
        & (links.c.kind == "task")
        & (links.c.role == "member")
    )


def primary(tx, tid):
    return select(links.c.owner_id).where(task_members(tx.lid), links.c.target_id == tid).limit(1)


def owner_column(tx):
    return primary(tx, tasks.c.id).scalar_subquery().label("owner")


def task_owners(tx, query):
    rows = tx.conn.execute(query.add_columns(tasks.c.revision, owner_column(tx)))
    return {row["id"]: row for row in rows.mappings()}


def insert_links(tx, owner, kind, pairs, role="member"):
    """Only for new pairs or after the caller has resolved any previous membership."""
    for batch in batched(pairs, 256):
        tx.conn.execute(links.insert(), [
            dict(library_id=tx.lid, owner_type=owner, owner_id=pid,
                 kind=kind, target_id=target, role=role)
            for pid, target in batch
        ])


def assign(tx, moves):
    """Replace only the old and new project edges, including any destination reference."""
    keys = [(pid, tid) for tid, old, new in moves for pid in (old, new) if pid]
    tx.conn.execute(delete(links).where(
        links.c.library_id == tx.lid, links.c.owner_type == "project", links.c.kind == "task",
        tuple_(links.c.owner_id, links.c.target_id).in_(keys),
    ))
    insert_links(tx, "project", "task", ((pid, tid) for tid, _, pid in moves))


def attach(tx, cmd, previous):
    """An existing primary membership already has the right role unless it is transferred."""
    key = dict(library_id=tx.lid, owner_type=cmd.owner_type, owner_id=cmd.id,
               kind=cmd.kind, target_id=cmd.target_id)
    if cmd.remove:
        tx.conn.execute(delete(links).filter_by(**key))
    elif not previous:
        stmt = insert(links).on_duplicate_key_update(role=cmd.role)
        tx.conn.execute(stmt, dict(**key, role=cmd.role))
    elif previous != cmd.id:
        require(cmd.transfer, "TRANSFER_REQUIRED", "Confirm transfer")
        modify(tx, "project", subject(tx, "project", previous), "transfer")
        assign(tx, [(cmd.target_id, previous, cmd.id)])


def move_children(tx, pid, rows, history, *, undo=None):
    """Move under the library lock, retaining the task and both project events in order."""
    ids = {entry["previous"] for entry in history.values() if entry["move"] and entry["previous"]}
    owners = {}
    if ids:
        query = select(projects.c.revision, *reminders.schedule_fields(projects)).where(
            projects.c.library_id == tx.lid, projects.c.id.in_(ids)
        )
        owners = {p["id"]: p for p in row_dicts(tx.conn.execute(query))}
        if undo:
            owners[pid] = dict(undo)
    scheduled = reminders.rows(tx.conn, tx.library, "project", owners) if owners else {}

    def change(owner, action):
        key = owner["id"]
        owner["revision"] += 1
        changed[key] = now()
        # No date or status changes during a transfer, even when many children share an owner.
        if instances := scheduled.pop(key, None):
            reminders.reschedule(tx, "project", owner, instances)
        subject_event(tx, "project", key, action, owner["revision"], owner["status"])

    for batch in batched(history.items(), 32):
        moves, changed, stamps = [], {}, {}
        with tx.batch_log():
            for child, entry in batch:
                prev, move = entry["previous"], entry["move"]
                if undo:
                    row = require_task(rows.get(id_key(child)))
                    require(
                        row["revision"] == entry["revision"] and row["owner"] == (pid if move else prev),
                        "PROMOTION_CHANGED",
                        "Child task changed",
                    )
                    if not move or not prev:
                        continue
                    dest = require_subject(owners.get(id_key(prev)))
                    require(dest["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen previous project")
                    change(owners[pid], "transfer")
                    change(dest, "restore_child")
                    moves.append((child, pid, prev))
                else:
                    stamps[child] = now()
                    entry["revision"] = task_event(tx, rows[child], "unlink_parent")
                    if not move:
                        continue
                    if prev:
                        change(require_subject(owners.get(prev)), "transfer")
                    moves.append((child, prev, pid))
            touch_tasks(tx, stamps)
            if moves:
                assign(tx, moves)
            if changed:
                versions = {key: owners[key]["revision"] for key in changed}
                tx.conn.execute(update(projects).where(projects.c.id.in_(changed)).values(
                    revision=case(versions, value=projects.c.id),
                    updated_at=case(changed, value=projects.c.id),
                ))
