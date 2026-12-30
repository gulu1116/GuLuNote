from contextlib import contextmanager
from itertools import batched, groupby
from sqlalchemy import delete, select, update
from app.core.types import uid, now
from app.core.errors import require
from app.infrastructure.edit import check
from app.modules.notes import read as notes
from app.modules.properties import TASK_FIELDS
from app.modules.reminders import service as reminders
from .commands import TaskDraft
from .graph import check_blockers
from .links import availability, deleted_note_ids, linked_notes, signed, task_proof, update_availability
from .read import find
from .schema import tasks, task_links
from . import dates, schedule


EDITABLE = ("title", "description", "plan_kind", "plan_start", "due_date")
SCHEDULE = {"plan_kind", "plan_start", "due_date", "start_date", "start_utc", "end_utc"}


def validate(values):
    kind, start = values["plan_kind"], values["plan_start"]
    title = (values["title"] or "").strip()
    require(title and values["description"] is not None
            and kind and (kind != "none" or start is None),
            "INVALID_INPUT", "Check task fields", 422)
    dates.period(kind, start)
    values["title"] = title


def change_details(fields, added, removed, rules):
    delta = dict(fields=sorted(fields), added=added, removed=sorted(removed))
    if rules is not None:
        delta["reminder_count"] = len(rules)
    return delta


def add_links(tx, pairs):
    for batch in batched(pairs, 512):
        tx.conn.execute(task_links.insert(), [
            dict(task_id=id, note_id=nid, is_broken=False) for id, nid in batch
        ])


def save(tx, cmd: TaskDraft, *, checked_notes=(), detail=False):
    [(id, event_id)] = create_tasks(tx, [cmd], checked_notes=checked_notes)
    if detail:
        return signed(tx, find(tx.conn, tx.lid, id), event_id)
    return {"id": id, "revision": "1"}


def create_tasks(tx, drafts, *, checked_notes=()):
    """单项和项目共用新建路径。逐项验证后批写，按原顺序产生事件与同步序号。"""

    def prepare(cmd: TaskDraft):
        fields = {k: getattr(cmd, k) for k in EDITABLE if k != "due_date"}
        fields.update(status=cmd.status or "Doing", priority=cmd.priority, task_type=cmd.task_type)
        timing = cmd.model_dump(include={"start_at", "end_at", "due_date"}, exclude_unset=True)
        zone = dates.Clock.read(tx.conn, tx.library).timezone if any(timing.values()) else None
        fields.update(dates.apply_endpoints({}, timing, zone))
        dates.validate(fields, zone)
        validate(fields)
        delta = change_details(fields, sorted(set(cmd.note_ids)), (), cmd.reminders)
        stamp = now()
        row = dict(id=uid(), library_id=tx.lid, created_at=stamp, updated_at=stamp, revision=1, **fields)
        return row, delta, cmd.reminders

    # No note or folder changes between batches under this library lock.
    checked = set(checked_notes)
    for batch in batched(map(prepare, drafts), 32):
        ids = dict.fromkeys(nid for _, delta, _ in batch for nid in delta["added"] if nid not in checked)
        if ids:
            notes.require_notes(tx.conn, tx.lid, *ids)
            checked.update(ids)
        # Each executemany must have the same optional timing columns.
        for _, rows in groupby((row for row, _, _ in batch), dict.keys):
            tx.conn.execute(tasks.insert(), list(rows))
        add_links(tx, ((row["id"], nid) for row, delta, _ in batch for nid in delta["added"]))
        for row, _, rules in batch:
            if rules is not None:
                reminders.sync(tx, "task", row, rules)
        created = []
        with tx.batch_log():
            for row, delta, _ in batch:
                tid = row["id"]
                event_id = tx.event("task", tid, "create", None, 1, delta=delta, at=row["created_at"])
                tx.change("task", tid, 1)
                created.append((tid, event_id))
        yield from created


def execute(tx, id, cmd, action):
    """One locked edit proof, including unavailable note links. Sign the result after applying changes."""
    old = find(tx.conn, tx.lid, id)
    relink = action == "patch" and (cmd.add_note_ids or cmd.remove_note_ids)
    linked = None if relink else linked_notes(tx.conn, tx.lid, [old["id"]])
    current = task_proof(tx.conn, tx.lid, old, tx.sign, linked)
    check(cmd, current, cmd.expected_revision)
    if action in ("edit", "patch"):
        return edit(tx, old, cmd, set(current["note_ids"]), linked, patch=action == "patch")
    if action == "undo":
        change = undo(tx, old, cmd.event_id)
    else:
        change = transition(tx, old, action, getattr(cmd, "reason", None))
    return signed(tx, *change, linked=linked)


def edit(tx, old, cmd, existing, linked, *, patch):
    require(not old["trashed_at"] and not old["cancelled_at"], "REVISION_CONFLICT", "Inactive task")
    if patch:
        add, remove = set(cmd.add_note_ids), set(cmd.remove_note_ids)
        require(not add & remove, "INVALID_INPUT", "Conflicting link changes", 422)
        require(remove <= existing, "REVISION_CONFLICT", "Check removed links and refresh")
        fields = cmd.fields
        updates, clock = schedule.preview(tx, old, cmd, confirm=True)
    else:
        submitted = set(cmd.note_ids) if "note_ids" in cmd.model_fields_set else existing
        require(existing <= submitted, "REVISION_CONFLICT", "Keep all links and refresh")
        add, remove, fields = submitted - existing, set(), cmd
        updates, required, clock, _ = schedule.prepare(tx, old, fields.model_dump(exclude_unset=True))
        require(not required, "PREVIEW_REQUIRED", "Review schedule first")
    values = {k: old[k] for k in EDITABLE}
    values.update(updates)
    for k in ("title", "description", "priority", "task_type", *TASK_FIELDS):
        if k in fields.model_fields_set:
            values[k] = getattr(fields, k)
    if "status" in fields.model_fields_set:
        if fields.status != "Todo" and old["status"] == "Todo":
            check_blockers(tx, old["id"], False)
        require(not old["completed_at"], "REVISION_CONFLICT", "Reopen the task first")
        values["status"] = fields.status or "Doing"
    if old["plan_kind"] != "none" and values["plan_kind"] == "none":
        require("plan_start" in updates, "INVALID_INPUT", "Clear plan start", 422)
    merged = {**old, **values}
    require(merged["priority"] and merged["task_type"], "INVALID_INPUT", "Choose task type", 422)
    if merged["task_type"] != old["task_type"] or clock.timezone != tx.library["timezone"]:
        dates.validate(merged, tx.library["timezone"])
    change = apply(tx, old, values, add, remove, existing, archive=patch and cmd.archive_day_a,
                   rules=fields.reminders, reminder_ids=fields.reminder_ids)
    return signed(tx, *change, removed=remove, linked=None if add or remove else linked)


def _revise(tx, old, fields, stamp):
    updates = dict(fields, revision=old["revision"] + 1, updated_at=stamp)
    tx.conn.execute(update(tasks).where(tasks.c.id == old["id"]).values(**updates))
    return {**old, **updates}


def transition(tx, old, action, reason=None):
    """在原凭据或转化撤销依赖已核验的同一事务内变更。"""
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
            return old, None, None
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
    row = _revise(tx, old, values, stamp)
    event_id = tx.event("task", tid, action, rev, row["revision"], delta=delta,
                        due_date=old["due_date"], at=stamp)
    instances = reminders.sync(tx, "task", row)
    tx.change("task", tid, row["revision"])
    return row, event_id, instances


def undo(tx, old, event_id):
    row = schedule.event(tx, old, event_id)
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
    return apply(tx, old, {**{k: old[k] for k in EDITABLE}, **values}, set(), set())


def apply(tx, old, values, add, remove, existing=frozenset(), *, archive=False,
          rules=None, reminder_ids=None):
    require(not old["promoted_project_id"], "TASK_PROMOTED", "Task converted to project")
    validate(values)
    notes.require_notes(tx.conn, tx.lid, *sorted(add))
    added = sorted(add - existing)
    fields = {k: v for k, v in values.items() if old[k] != v}
    if rules is None and not (fields or added or remove):
        return old, None, None
    stamp = now()
    row = _revise(tx, old, fields, stamp)
    id, rev = row["id"], row["revision"]
    if remove:
        tx.conn.execute(delete(task_links).where(task_links.c.task_id == id,
                                                task_links.c.note_id.in_(remove)))
    add_links(tx, ((id, nid) for nid in added))
    changes = change_details(fields, added, remove, rules)
    changes.update({key: [old[key], fields[key]] for key in TASK_FIELDS if key in fields})
    scheduled = SCHEDULE.intersection(fields)
    if scheduled:
        changes["before_schedule"] = {
            key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in old.items() if key in SCHEDULE | {"start_timezone", "end_timezone"}
        }
        changes["after_schedule"] = dates.stamp(row)
    instances = None
    if rules is not None or scheduled:
        instances = reminders.sync(tx, "task", row, rules, reminder_ids)
    if archive:
        changes["archived_day_a"] = {"plan_kind":"day", "plan_start":str(old["plan_start"])}
    event_id = tx.event("task", id, "edit", old["revision"], rev, delta=changes, at=stamp)
    tx.change("task", id, rev)
    return row, event_id, instances


@contextmanager
def set_note_availability(tx, note_ids, available):
    """03 在此上下文内一次更新本批成员与目录，退出时只推进仍在的关系。"""
    ids = frozenset(note_ids)
    if hasattr(tx, "task_note_batch"):
        require(ids <= tx.task_note_batch, "INVALID_LINK", "Missing batch members")
        yield
        return
    before = {key: reason for key, (_, reason, _) in availability(tx, ids)}
    tx.task_note_batch = ids
    try:
        yield
    finally:
        del tx.task_note_batch
    after = dict(availability(tx, ids))
    require(after.keys() <= before.keys(), "INVALID_LINK", "Unexpected new links")
    update_availability(tx, before, after, available)


def note_deleted(tx, ids):
    # 旧入口按单篇通知，只有确认过永久删除的对象可以重复通知。
    from app.infrastructure.schema import changes

    unchecked = ({ids} if isinstance(ids, str) else set(ids)) - getattr(tx, "task_note_batch", set())
    if not unchecked:
        return
    confirmed = select(changes.c.entity_id).where(
        changes.c.library_id == tx.lid, changes.c.entity_type == "note",
        changes.c.action == "delete", changes.c.revision == 0)
    linked = tx.conn.scalar(
        select(task_links.c.task_id).join(tasks, tasks.c.id == task_links.c.task_id)
        .where(tasks.c.library_id == tx.lid, task_links.c.note_id.in_(unchecked),
               task_links.c.note_id.not_in(confirmed),
               task_links.c.note_id.not_in(deleted_note_ids(tx.lid))).limit(1)
    )
    require(not linked, "UPGRADE_REQUIRED", "请使用支持批量关联更新的删除入口", 409)
