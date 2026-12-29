from contextlib import contextmanager
from app.worker.registry import handlers
from sqlalchemy import delete, select, update
from app.core.types import uid, now, iso
from app.core.errors import require
from app.modules.notes import service as notes
from app.worker.queue import publish
from app.modules.properties import TASK_FIELDS
from app.modules.reminders import service as reminders
from .commands import TaskDraft
from .schema import tasks, task_links


from . import dates
from .dates import in_view as in_view, period as period


delete_hooks = []


def public(t):
    d = dict(t)
    d["revision"] = str(d["revision"])
    for k in ["created_at", "updated_at", "completed_at", "cancelled_at", "trashed_at", "start_utc", "end_utc"]:
        d[k] = iso(d[k])
    for k in ["plan_start", "due_date", "start_date"]:
        d[k] = d[k].isoformat() if d[k] else None
    d.update(dates.stamp(t))
    return d


EDITABLE = ("title", "description", "plan_kind", "plan_start", "due_date")
SCHEDULE = {"plan_kind", "plan_start", "due_date", "start_date", "start_utc", "end_utc"}


def find(conn, lid, id):
    row = (
        conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == lid))
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "Task not found", 404)
    return row


def save(tx, cmd: TaskDraft):
    """普通入口、转化和 AI 共用的新建路径。"""
    fields = {k: getattr(cmd, k) for k in EDITABLE if k != "due_date"}
    fields.update(status=cmd.status or "Doing", priority=cmd.priority, task_type=cmd.task_type)
    zone = dates.Clock.read(tx.conn, tx.library).timezone
    fields.update(dates.apply_endpoints({}, cmd.model_dump(exclude_unset=True), zone))
    dates.validate(fields, zone)
    return apply(tx, None, fields, set(cmd.note_ids), set(), rules=cmd.reminders)


def edit(tx, old, cmd, *, patch, db=None):
    from . import schedule

    require(not old["trashed_at"] and not old["cancelled_at"], "REVISION_CONFLICT", "Inactive task")
    existing = set(tx.conn.scalars(
        select(task_links.c.note_id).where(task_links.c.task_id == old["id"])
    ))
    if patch:
        add, remove = set(cmd.add_note_ids), set(cmd.remove_note_ids)
        require(not add & remove, "INVALID_INPUT", "Conflicting link changes", 422)
        require(remove <= existing, "REVISION_CONFLICT", "Check removed links and refresh")
        fields = cmd.fields
        updates = schedule.preview(db, tx, old, cmd, confirm=True)
    else:
        submitted = set(cmd.note_ids) if "note_ids" in cmd.model_fields_set else existing
        require(existing <= submitted, "REVISION_CONFLICT", "Keep all links and refresh")
        add, remove, fields = submitted - existing, set(), cmd
        updates, required, _ = schedule.prepare(tx, old, fields.model_dump(exclude_unset=True))
        require(not required, "PREVIEW_REQUIRED", "Review schedule first")
    values = {k: old[k] for k in EDITABLE}
    values.update(updates)
    for k in ("title", "description", "priority", "task_type", *TASK_FIELDS):
        if k in fields.model_fields_set:
            values[k] = getattr(fields, k)
    if "status" in fields.model_fields_set:
        if fields.status != "Todo" and old["status"] == "Todo":
            from app.modules.projects.relations import check_blockers
            check_blockers(tx, old["id"], False)
        require(not old["completed_at"], "REVISION_CONFLICT", "Reopen the task first")
        values["status"] = fields.status or "Doing"
    if old["plan_kind"] != "none" and values["plan_kind"] == "none":
        require("plan_start" in updates, "INVALID_INPUT", "Clear plan start", 422)
    merged = {**old, **values}
    require(merged["priority"] and merged["task_type"], "INVALID_INPUT", "Choose task type", 422)
    dates.validate(merged, tx.library["timezone"])
    return apply(tx, old, values, add, remove, existing, archive=patch and cmd.archive_day_a,
                 rules=fields.reminders, reminder_ids=fields.reminder_ids)


def transition(tx, old, action, reason=None):
    """在原凭据或转化撤销依赖已核验的同一事务内变更。"""
    from app.modules.projects.relations import check_blockers
    require(not old["promoted_project_id"], "TASK_PROMOTED", "Task converted to project")
    if action == "complete" and not old["completed_at"]:
        check_blockers(tx, old["id"], True, reason)
    stamp = now()
    tid, rev = old["id"], old["revision"]
    done = bool(old["completed_at"])
    cancelled = bool(old["cancelled_at"])
    require(bool(old["trashed_at"]) == (action == "restore"),
            "REVISION_CONFLICT", "Check trash state")
    delta = {}
    if action in ("complete", "reopen"):
        require(not cancelled, "REVISION_CONFLICT", "Reopen cancelled task first")
        target = action == "complete"
        if target == done:
            return
        values = dict(status="Done" if target else old["previous_status"] or "Todo",
                      completed_at=stamp if target else None,
                      previous_status=old["status"] if target else None)
        end = dates.bounds(old, tx.library["timezone"])[1]
        if reason:
            delta["override"] = reason
        delta.update(completed=target, previous_status=old["status"], end_at=dates.endpoint(old,"end"),
                     on_time=(stamp < end if old["due_date"] else stamp <= end) if end and target else None)
    elif action == "cancel":
        require(not done and not cancelled, "REVISION_CONFLICT", "Check task status")
        values = dict(cancelled_at=stamp, cancel_reason=reason)
        delta["reason"] = reason
    elif action == "reopen_cancelled":
        require(cancelled, "REVISION_CONFLICT", "Task is not cancelled")
        values = dict(cancelled_at=None, cancel_reason=None, status="Todo")
    else:
        require(action in ("delete", "restore"), "INVALID_INPUT", "Unknown action", 422)
        values = dict(trashed_at=stamp if action == "delete" else None)
    tx.conn.execute(update(tasks).where(tasks.c.id == tid).values(
        **values, revision=rev + 1, updated_at=stamp))
    tx.event("task", tid, action, rev, rev + 1, delta=delta, due_date=old["due_date"], at=stamp)
    reminders.sync(tx, "task", {**old, **values})
    tx.change("task", tid, rev + 1)


def undo(tx, old, event_id):
    from .schedule import event
    row = event(tx, old, event_id)
    require(row["after_revision"] == old["revision"] and row["epoch"] == tx.epoch,
            "REVISION_CONFLICT", "Task changed since the operation")
    if row["action"] == "complete":
        return transition(tx, old, "reopen")
    delta = row["delta"]
    require(row["action"] == "edit" and delta.get("before_schedule")
            and not old["trashed_at"] and not old["cancelled_at"],
            "REVISION_CONFLICT", "Schedule cannot be undone")
    values = dict(delta["before_schedule"])
    from datetime import date, datetime
    for key in ("plan_start", "start_date", "due_date", "start_utc", "end_utc"):
        if values[key]:
            values[key] = (datetime if key.endswith("_utc") else date).fromisoformat(values[key])
    dates.validate({**old, **values}, tx.library["timezone"])
    apply(tx, old, {**{k: old[k] for k in EDITABLE}, **values}, set(), set())


def apply(tx, old, values, add, remove, existing=frozenset(), *, archive=False,
          rules=None, reminder_ids=None):
    require(not old or not old["promoted_project_id"], "TASK_PROMOTED", "Task converted to project")
    kind, start = values["plan_kind"], values["plan_start"]
    require(values["title"] and values["title"].strip() and values["description"] is not None
            and kind and (kind != "none" or start is None),
            "INVALID_INPUT", "Check task fields", 422)
    period(kind, start)
    values["title"] = values["title"].strip()
    for nid in sorted(add):
        notes.get(tx.conn, tx.lid, nid)
    added = sorted(add - existing)
    fields = {k: v for k, v in values.items() if not old or old[k] != v}
    if old and rules is None and not (fields or added or remove):
        return {"id": old["id"], "revision": str(old["revision"])}
    id = old["id"] if old else uid()
    rev = old["revision"] + 1 if old else 1
    stamp = now()
    if old:
        tx.conn.execute(update(tasks).where(tasks.c.id == id)
                        .values(**fields, updated_at=stamp, revision=rev))
    else:
        tx.conn.execute(tasks.insert().values(id=id, library_id=tx.lid, created_at=stamp,
                                              updated_at=stamp, revision=rev, **fields))
    if remove:
        tx.conn.execute(delete(task_links).where(task_links.c.task_id == id,
                                                task_links.c.note_id.in_(remove)))
    if added:
        tx.conn.execute(task_links.insert(), [
            dict(task_id=id, note_id=nid, is_broken=False) for nid in added
        ])
    changes = {key: [old[key] if old else None, fields[key]]
               for key in TASK_FIELDS if key in fields}
    if old and SCHEDULE.intersection(fields):
        changes["before_schedule"] = {
            key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in old.items() if key in SCHEDULE | {"start_timezone", "end_timezone"}
        }
        changes["after_schedule"] = dates.stamp({**old, **fields})
    if rules is not None or (old and SCHEDULE.intersection(fields)):
        reminders.sync(tx, "task", {**(old or {}), **values, "id": id}, rules, reminder_ids)
    if rules is not None:
        changes["reminder_count"] = len(rules)
    if archive:
        changes["archived_day_a"] = {"plan_kind":"day", "plan_start":str(old["plan_start"])}
    tx.event("task", id, "edit" if old else "create", old["revision"] if old else None, rev,
             delta={"fields": sorted(fields), "added": added, "removed": sorted(remove),
                    **changes}, at=stamp)
    tx.change("task", id, rev)
    return {"id": id, "revision": str(rev)}


def prune(db, job):
    from app.modules.notes.history_limit import execute

    publish(db, job, lambda tx: execute(tx, job))


@contextmanager
def set_note_availability(tx, note_ids, available):
    """03 在此上下文内一次更新本批成员与目录，退出时只推进仍在的关系。"""
    from .links import projected, update_availability

    ids = frozenset(note_ids)
    if hasattr(tx, "task_note_batch"):
        require(ids <= tx.task_note_batch, "INVALID_LINK", "Missing batch members")
        yield
        return
    condition = task_links.c.note_id.in_(ids)
    before = {(tid, edge["note_id"]): edge["reason"]
              for tid, _, edge in projected(tx.conn, tx.lid, condition)}
    tx.task_note_batch = ids
    try:
        yield
    finally:
        del tx.task_note_batch
    after = {(tid, edge["note_id"]): (raw, edge["reason"])
             for tid, raw, edge in projected(tx.conn, tx.lid, condition)}
    require(after.keys() <= before.keys(), "INVALID_LINK", "Unexpected new links")
    update_availability(tx, before, after, available)


def note_deleted(tx, nid):
    # 旧入口在改状态之后才通知，无法从原始位反推删除前的实际失效原因。
    if nid in getattr(tx, "task_note_batch", ()):
        return
    from app.infrastructure.schema import changes, tombstones

    linked = tx.conn.scalar(
        select(task_links.c.task_id).join(tasks, tasks.c.id == task_links.c.task_id)
        .where(tasks.c.library_id == tx.lid, task_links.c.note_id == nid).limit(1)
    )
    if not linked:
        return
    # 确认后清理可重复通知。回收也写 delete，只有永久删除确认写 revision=0。
    confirmed = tx.conn.scalar(select(changes.c.seq).where(
        changes.c.library_id == tx.lid, changes.c.entity_type == "note",
        changes.c.entity_id == nid, changes.c.action == "delete", changes.c.revision == 0,
    ).limit(1))
    if not confirmed:
        confirmed = tx.conn.scalar(select(tombstones.c.entity_id).where(
            tombstones.c.library_id == tx.lid, tombstones.c.entity_type == "note",
            tombstones.c.entity_id == nid,
        ).limit(1))
    require(confirmed, "UPGRADE_REQUIRED", "请使用支持批量关联更新的删除入口", 409)


notes.delete_hooks.append(note_deleted)
handlers["history_prune"] = prune
