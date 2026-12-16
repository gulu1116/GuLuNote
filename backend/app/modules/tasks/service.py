from app.worker.registry import handlers
from datetime import date, timedelta
from sqlalchemy import select, update
from app.core.types import uid, now, iso
from app.core.errors import require
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.worker.queue import publish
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


def save(tx, cmd, id=None):
    old = None
    if id:
        old = (
            tx.conn.execute(select(tasks).where(tasks.c.id == id, tasks.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(old, "NOT_FOUND", "事项不存在", 404)
        require(old["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "事项已变化")
        keep = {
            key: old[key]
            for key in ("description", "plan_kind", "plan_start", "due_date")
            if key not in cmd.model_fields_set
        }
        cmd = cmd.model_copy(update=keep)
    period(cmd.plan_kind, cmd.plan_start)
    require(
        bool(cmd.title.strip()) and (cmd.plan_kind != "none" or cmd.plan_start is None),
        "INVALID_INPUT",
        "事项标题或计划日期不正确",
        422,
    )
    id = id or uid()
    v = dict(
        title=cmd.title,
        description=cmd.description,
        plan_kind=cmd.plan_kind,
        plan_start=cmd.plan_start,
        due_date=cmd.due_date,
        revision=old["revision"] + 1 if old else 1,
        updated_at=now(),
    )
    old_links = (
        set(
            tx.conn.execute(
                select(task_links.c.note_id).where(task_links.c.task_id == id)
            ).scalars()
        )
        if old
        else set()
    )
    submitted = set(cmd.note_ids) if "note_ids" in cmd.model_fields_set else old_links
    require(not old_links - submitted, "REVISION_CONFLICT", "Keep all links and refresh")
    for nid in sorted(submitted - old_links):
        notes.get(tx.conn, tx.lid, nid)
    if old:
        tx.conn.execute(update(tasks).where(tasks.c.id == id).values(**v))
    else:
        tx.conn.execute(tasks.insert().values(id=id, library_id=tx.lid, created_at=now(), **v))
    for nid in sorted(submitted - old_links):
        tx.conn.execute(task_links.insert().values(task_id=id, note_id=nid, is_broken=False))
    if old:
        tx.event(
            "task",
            id,
            "edit",
            old["revision"],
            v["revision"],
            delta={
                "fields": sorted(
                    k for k in v if k not in {"updated_at", "revision"} and v[k] != old[k]
                ),
                "added": sorted(submitted - old_links),
            },
        )
    else:
        tx.event("task", id, "create", None, 1)
    tx.change("task", id, v["revision"])
    return {"id": id, "revision": str(v["revision"])}


def prune(db, job):
    def action(tx):
        limit = notes.setting(tx.conn, tx.lid, "version_limit", 20)
        for id in tx.conn.execute(select(nt.c.id).where(nt.c.library_id == tx.lid)).scalars():
            notes.prune(tx, id, limit)
        return {"limit": limit}

    publish(db, job, action)


def note_deleted(tx, nid):
    ids = list(
        tx.conn.execute(
            select(task_links.c.task_id).where(
                task_links.c.note_id == nid, task_links.c.is_broken.is_(False)
            )
        ).scalars()
    )
    tx.conn.execute(update(task_links).where(task_links.c.note_id == nid).values(is_broken=True))
    for id in ids:
        tx.conn.execute(update(tasks).where(tasks.c.id == id).values(revision=tasks.c.revision + 1))
        revision = tx.conn.scalar(select(tasks.c.revision).where(tasks.c.id == id))
        tx.change("task", id, revision)


notes.delete_hooks.append(note_deleted)
handlers["history_prune"] = prune
