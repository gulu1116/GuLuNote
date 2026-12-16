from contextlib import contextmanager
from app.worker.registry import handlers
from datetime import date, timedelta
from sqlalchemy import delete, select, update
from app.core.types import uid, now, iso
from app.core.errors import require
from app.modules.notes import service as notes
from app.worker.queue import publish
from app.modules.properties import TASK_FIELDS
from .schema import tasks, task_links

delete_hooks = []


def period(kind, start):
    try:
        return _period(kind, start)
    except (ValueError, OverflowError):
        require(False, "INVALID_INPUT", "计划日期超出可表示范围", 422)


def _period(kind, start):
    if kind == "none":
        return None, None
    require(start is not None, "INVALID_INPUT", "计划日期不能为空", 422)
    if kind == "day":
        return start, start + timedelta(days=1)
    if kind == "week":
        require(start.weekday() == 0, "INVALID_INPUT", "周计划必须从周一开始", 422)
        return start, start + timedelta(days=7)
    if kind == "month":
        require(start.day == 1, "INVALID_INPUT", "月计划必须从月首开始", 422)
        return start, date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    require(
        kind == "year" and start.month == start.day == 1,
        "INVALID_INPUT",
        "年计划必须从年首开始",
        422,
    )
    return start, date(start.year + 1, 1, 1)


def in_view(t, view, anchor):
    if view == "all":
        return True
    if view == "none":
        return t["plan_kind"] == "none"
    rank = {"day": 0, "week": 1, "month": 2, "year": 3}
    require(view in rank, "INVALID_INPUT", "时间视图无效", 422)
    starts = {
        "day": anchor,
        "week": anchor - timedelta(days=anchor.weekday()),
        "month": anchor.replace(day=1),
        "year": anchor.replace(month=1, day=1),
    }
    a, b = period(view, starts[view])
    if t.get("due_date") and a <= t["due_date"] < b:
        return True
    if t["plan_kind"] == "none" or rank[t["plan_kind"]] > rank[view]:
        return False
    x, y = period(t["plan_kind"], t["plan_start"])
    return x < b and a < y


def public(t):
    d = dict(t)
    d["revision"] = str(d["revision"])
    for k in ["created_at", "updated_at", "completed_at"]:
        d[k] = iso(d[k])
    for k in ["plan_start", "due_date"]:
        d[k] = d[k].isoformat() if d[k] else None
    return d


EDITABLE = ("title", "description", "plan_kind", "plan_start", "due_date")


def find(conn, lid, id):
    row = (
        conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == lid))
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "Task not found", 404)
    return row


def save(tx, cmd):
    """普通入口和 AI 共用的新建路径。"""
    fields = {k: getattr(cmd, k) for k in EDITABLE}
    return apply(tx, None, fields, set(cmd.note_ids), set())


def edit(tx, old, cmd, *, patch):
    existing = set(tx.conn.scalars(
        select(task_links.c.note_id).where(task_links.c.task_id == old["id"])
    ))
    if patch:
        add, remove = set(cmd.add_note_ids), set(cmd.remove_note_ids)
        require(not add & remove, "INVALID_INPUT", "Conflicting link changes", 422)
        require(remove <= existing, "REVISION_CONFLICT", "Check removed links and refresh")
        fields = cmd.fields
    else:
        submitted = set(cmd.note_ids) if "note_ids" in cmd.model_fields_set else existing
        require(existing <= submitted, "REVISION_CONFLICT", "Keep all links and refresh")
        add, remove, fields = submitted - existing, set(), cmd
    values = {k: getattr(fields, k) if k in fields.model_fields_set else old[k] for k in EDITABLE}
    if patch:
        values.update({k: getattr(fields, k) for k in TASK_FIELDS if k in fields.model_fields_set})
    if old["plan_kind"] != "none" and values["plan_kind"] == "none":
        require("plan_start" in fields.model_fields_set, "INVALID_INPUT", "Clear plan start", 422)
    return apply(tx, old, values, add, remove, existing)


def apply(tx, old, values, add, remove, existing=frozenset()):
    kind, start = values["plan_kind"], values["plan_start"]
    require(values["title"] and values["title"].strip() and values["description"] is not None
            and kind and (kind != "none" or start is None),
            "INVALID_INPUT", "Check task fields", 422)
    period(kind, start)
    for nid in sorted(add):
        notes.get(tx.conn, tx.lid, nid)
    added = sorted(add - existing)
    fields = {k: v for k, v in values.items() if not old or old[k] != v}
    if old and not (fields or added or remove):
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
