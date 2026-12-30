"""任务关联按目标当前可用性投影，保留原始位供 01 原行签名验证。"""
from collections import defaultdict
from itertools import batched

from sqlalchemy import bindparam, case, func, select, tuple_, update

from app.core.errors import require
from app.core.types import now
from app.infrastructure.edit import proof_factory
from app.infrastructure.schema import events, tombstones
from app.modules.catalog.queries import blocked_folders
from app.modules.notes.read import active_notes
from app.modules.notes.schema import notes
from app.modules.reminders import service as reminders
from .schema import task_links as edges, tasks
from .read import AVAILABLE_TASK, public
from app.modules.properties import TASK_FIELDS


_LID = bindparam("lid")
_PROOF = select(
    edges.c.note_id, edges.c.is_broken,
    edges.c.note_id.in_(active_notes(_LID, notes.c.id, include_archived=True)),
).where(edges.c.task_id == bindparam("tid")).order_by(edges.c.note_id)


def _proof(sign, row, item, links):
    return {
        **sign("task", row, {**item, "links": links}),
        "property_fields": TASK_FIELDS,
        "note_ids": [link[0] for link in links],
    }


def task_proof(conn, lid, row, sign, linked=None):
    if linked is None:
        # Previews, conversions and relinking only need the signed triples.
        links = [list(r) for r in conn.execute(_PROOF, {"lid": lid, "tid": row["id"]})]
    else:
        links, _ = linked[row["id"]]
    return _proof(sign, row, public(row), links)


def deleted_note_ids(lid):
    return select(tombstones.c.entity_id).where(
        tombstones.c.library_id == lid, tombstones.c.entity_type == "note"
    )


_PROJECTION = (
    select(edges.c.task_id, edges.c.note_id, edges.c.is_broken, tasks.c.revision,
           notes.c.library_id, notes.c.state, notes.c.archived_at,
           notes.c.folder_id.in_(blocked_folders(_LID)), edges.c.note_id.in_(deleted_note_ids(_LID)))
    .join(tasks, tasks.c.id == edges.c.task_id)
    .outerjoin(notes, notes.c.id == edges.c.note_id)
    .where(tasks.c.library_id == _LID)
    .order_by(edges.c.task_id, edges.c.note_id)
)
_BY_TASK = _PROJECTION.where(edges.c.task_id.in_(bindparam("ids", expanding=True)))
_BY_NOTE = _PROJECTION.where(edges.c.note_id.in_(bindparam("ids", expanding=True)))


def _projected(conn, lid, query, ids):
    rows = conn.execute(query, {"lid": lid, "ids": ids})
    for tid, nid, raw, rev, owner, state, archived, blocked, deleted in rows:
        if owner is None:
            reason = "deleted" if deleted else "missing"
        elif owner != lid or state not in {"active", "trashed", "deleting"}:
            # Proofs include invalid targets as unavailable. A patch can remove them.
            reason = "invalid"
        elif state == "deleting":
            reason = "deleted"
        elif state == "trashed" or blocked:
            reason = "trashed"
        else:
            reason = None
        yield tid, nid, raw, rev, reason, bool(archived)


def _checked(reason):
    require(reason != "invalid", "INVALID_LINK", "Check linked note identity and state")
    return reason


def availability(tx, ids):
    for tid, nid, raw, rev, reason, _ in _projected(tx.conn, tx.lid, _BY_NOTE, ids):
        yield (tid, nid), (raw, _checked(reason), rev)


def linked_notes(conn, lid, ids):
    """One ordered set per task. Sign the stored flags and expose current availability."""
    grouped = defaultdict(lambda: ([], []))
    for tid, nid, raw, _, reason, archived in _projected(conn, lid, _BY_TASK, ids):
        state, details = grouped[tid]
        state.append([nid, raw, reason is None])
        details.append(dict(note_id=nid, is_broken=bool(reason), reason=reason,
                            archived=not reason and archived))
    return grouped


def signed_rows(db, conn, library, rows):
    if not rows:
        return []
    for row in rows:
        require(row["library_id"] == library["id"], "NOT_FOUND", "Task not found", 404)
    return _describe(conn, library, rows, proof_factory(db, conn, library))


def _describe(conn, library, rows, sign, linked=None, scheduled=None):
    ids = [row["id"] for row in rows]
    if linked is None:
        linked = linked_notes(conn, library["id"], ids)
    for _, details in linked.values():
        for link in details:
            _checked(link["reason"])
    if scheduled is None:
        scheduled = reminders.rows(conn, library, "task", ids, delivery=False)
    result = []
    for row in rows:
        tid = row["id"]
        item = public(row)
        state, details = linked[tid]
        item.update(_proof(sign, row, item, state))
        item["note_links"] = details
        item.update(reminders.fields(scheduled[tid]))
        result.append(item)
    return result


def counts(tx, ids):
    values = dict.fromkeys(ids, 0)
    if values:
        values.update(tx.conn.execute(
            select(edges.c.note_id, func.count())
            .join(tasks, tasks.c.id == edges.c.task_id)
            .where(tasks.c.library_id == tx.lid, AVAILABLE_TASK, edges.c.note_id.in_(ids))
            .group_by(edges.c.note_id)
        ).all())
    return values


def update_availability(tx, before, after, available):
    changes, edges_to_update = {}, []
    for (tid, nid), (raw, reason, rev) in after.items():
        require((reason is None) == available, "INVALID_LINK", "Check note availability")
        previous = before[(tid, nid)]
        if previous == reason:
            continue
        if raw != bool(reason):
            edges_to_update.append((tid, nid))
        _, delta = changes.setdefault(tid, (rev, []))
        delta.append({"note_id": nid, "before": previous, "after": reason})
    for pairs in batched(edges_to_update, 512):
        tx.conn.execute(update(edges).where(
            tuple_(edges.c.task_id, edges.c.note_id).in_(pairs)
        ).values(is_broken=not available))

    # 同一事务可依次清理多个回收组。只补齐本事务尚未提交的那一份差异。
    if not hasattr(tx, "task_availability"):
        tx.task_availability = {}
    for group in batched(changes.items(), 256):
        stamps = {}
        with tx.batch_log():
            for tid, (rev, delta) in group:
                if tid in tx.task_availability:
                    pending = tx.task_availability[tid]
                    pending.extend(delta)
                    pending.sort(key=lambda edge: edge["note_id"])
                    result = tx.conn.execute(update(events).where(
                        tx.current_events("task", tid), events.c.operation_id == tx.operation_id,
                        events.c.action == "edit", events.c.item == 0,
                    ).values(delta={"availability": pending}))
                    require(result.rowcount == 1, "INVALID_LINK", "Missing availability event")
                    continue
                tx.task_availability[tid] = delta
                stamps[tid] = now()
                tx.event("task", tid, "edit", rev, rev + 1, delta={"availability": delta}, at=stamps[tid])
                tx.change("task", tid, rev + 1)
            touch_tasks(tx, stamps)


def touch_tasks(tx, stamps):
    if stamps:
        tx.conn.execute(update(tasks).where(tasks.c.id.in_(stamps)).values(
            revision=tasks.c.revision + 1, updated_at=case(stamps, value=tasks.c.id),
        ))


def signed(tx, row, event_id, instances=None, *, removed=(), linked=None):
    scheduled = None if instances is None else {row["id"]: instances}
    result = _describe(tx.conn, tx.library, [row], tx.sign, linked, scheduled)[0]
    result["event_id"] = event_id or tx.event_id("task", row)
    result["note_task_counts"] = counts(tx, set(result["note_ids"]).union(removed))
    return result
