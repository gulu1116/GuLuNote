"""任务关联按目标当前可用性投影，保留原始位供 01 原行签名验证。"""
from collections import defaultdict

from sqlalchemy import func, select

from app.core.errors import require
from app.infrastructure.edit import proof, proof_factory
from app.infrastructure.schema import tombstones
from app.modules.catalog.queries import blocked_folders
from app.modules.notes.schema import notes
from app.modules.reminders import service as reminders
from .schema import task_links as edges, tasks
from .service import public
from app.modules.properties import TASK_FIELDS


def task_proof(db, conn, library, row):
    blocked = blocked_folders(library["id"])
    available = select(notes.c.id).where(
        notes.c.library_id == library["id"],
        notes.c.state == "active",
        notes.c.folder_id.not_in(blocked),
    )
    links = list(
        conn.execute(
            select(
                edges.c.note_id, edges.c.is_broken, edges.c.note_id.in_(available)
            )
            .where(edges.c.task_id == row["id"])
            .order_by(edges.c.note_id)
        )
    )
    state = public(row)
    state["links"] = [list(r) for r in links]
    return {**proof(db, conn, library, "task", row, state), "note_ids": [r[0] for r in links]}


def projected(conn, lid, condition):
    blocked = blocked_folders(lid)
    deleted = select(tombstones.c.entity_id).where(
        tombstones.c.library_id == lid, tombstones.c.entity_type == "note"
    )
    query = (
        select(edges, notes.c.library_id, notes.c.state, notes.c.archived_at,
               notes.c.folder_id.in_(blocked).label("blocked"),
               edges.c.note_id.in_(deleted).label("deleted"))
        .join(tasks, tasks.c.id == edges.c.task_id)
        .outerjoin(notes, notes.c.id == edges.c.note_id)
        .where(tasks.c.library_id == lid, condition)
        .order_by(edges.c.task_id, edges.c.note_id)
    )
    for row in conn.execute(query):
        if row.library_id is None:
            reason = "deleted" if row.deleted else "missing"
        else:
            require(row.library_id == lid and row.state in {"active", "trashed", "deleting"},
                    "INVALID_LINK", "Check linked note identity and state")
            if row.state == "deleting":
                reason = "deleted"
            elif row.state == "trashed" or row.blocked:
                reason = "trashed"
            else:
                reason = None
        yield row.task_id, row.is_broken, {
            "note_id": row.note_id, "is_broken": bool(reason), "reason": reason,
            "archived": not reason and bool(row.archived_at),
        }


def signed_rows(db, conn, library, rows):
    if not rows:
        return []
    grouped = defaultdict(list)
    state = defaultdict(list)
    for row in rows:
        require(row["library_id"] == library["id"], "NOT_FOUND", "Task not found", 404)
    ids = [row["id"] for row in rows]
    for tid, raw, edge in projected(conn, library["id"], edges.c.task_id.in_(ids)):
        grouped[tid].append(edge)
        # 与 task_proof 的 [ID, 原值, 实际有效性] 完全一致。
        state[tid].append([edge["note_id"], raw, not edge["is_broken"]])
    scheduled = reminders.rows(conn, library, "task", ids)
    sign = proof_factory(db, conn, library)
    result = []
    for row in rows:
        tid = row["id"]
        item = public(row)
        item.update(sign("task", row, {**item, "links": state[tid]}))
        item.update(property_fields=TASK_FIELDS, note_ids=[e["note_id"] for e in grouped[tid]], note_links=grouped[tid])
        item.update(reminders.fields(scheduled[tid]))
        result.append(item)
    return result


def counts(tx, ids):
    values = dict.fromkeys(ids, 0)
    if values:
        values.update(tx.conn.execute(
            select(edges.c.note_id, func.count())
            .join(tasks, tasks.c.id == edges.c.task_id)
            .where(tasks.c.library_id == tx.lid, tasks.c.trashed_at.is_(None),
                   tasks.c.cancelled_at.is_(None), tasks.c.promoted_project_id.is_(None), edges.c.note_id.in_(ids))
            .group_by(edges.c.note_id)
        ).all())
    return values


def update_availability(tx, before, after, available):
    from sqlalchemy import update
    from app.core.types import now
    from app.infrastructure.schema import events

    changes = defaultdict(list)
    for (tid, nid), (raw, reason) in after.items():
        require((reason is None) == available, "INVALID_LINK", "Check note availability")
        previous = before[(tid, nid)]
        if previous == reason:
            continue
        if raw != bool(reason):
            tx.conn.execute(update(edges).where(edges.c.task_id == tid, edges.c.note_id == nid)
                            .values(is_broken=bool(reason)))
        changes[tid].append({"note_id": nid, "before": previous, "after": reason})
    # 同一事务可依次清理多个回收组。只补齐本事务尚未提交的那一份差异。
    if not hasattr(tx, "task_availability"):
        tx.task_availability = {}
    for tid, delta in changes.items():
        if tid in tx.task_availability:
            pending = tx.task_availability[tid]
            pending.extend(delta)
            pending.sort(key=lambda edge: edge["note_id"])
            result = tx.conn.execute(update(events).where(
                events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
                events.c.operation_id == tx.operation_id, events.c.entity_type == "task",
                events.c.entity_id == tid, events.c.action == "edit", events.c.item == 0,
            ).values(delta={"availability": pending}))
            require(result.rowcount == 1, "INVALID_LINK", "Missing availability event")
            continue
        tx.task_availability[tid] = delta
        rev = tx.conn.scalar(select(tasks.c.revision).where(tasks.c.id == tid))
        stamp = now()
        tx.conn.execute(update(tasks).where(tasks.c.id == tid)
                        .values(revision=rev + 1, updated_at=stamp))
        tx.event("task", tid, "edit", rev, rev + 1, delta={"availability": delta}, at=stamp)
        tx.change("task", tid, rev + 1)


def signed(db, tx, id, removed=()):
    from .service import find
    row = find(tx.conn, tx.lid, id)
    result = signed_rows(db, tx.conn, tx.library, [row])[0]
    from app.infrastructure.schema import events

    result["event_id"] = tx.conn.scalar(select(events.c.id).where(
        events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
        events.c.entity_type == "task", events.c.entity_id == id,
        events.c.after_revision == row["revision"]))
    result["note_task_counts"] = counts(tx, set(result["note_ids"]).union(removed))
    return result
