"""库头锁内串行控制计时。记录半开区间 [start, stop)，暂停时间永不入账。"""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field
from sqlalchemy import select, update

from app.core.errors import require
from app.core.types import Command, iso, now, uid
from app.modules.catalog.queries import blocked_folders
from app.modules.notes.schema import notes
from app.modules.projects.schema import projects
from app.modules.tasks.dates import local, midnight
from app.modules.tasks.read import OPEN_TASK
from app.modules.tasks.schema import tasks
from .schema import focus_sessions as f

DAY = timedelta(days=1)


class Timer(Command):
    action: Literal["start", "pause", "resume", "stop", "cancel", "correct", "finish"]
    id: str | None = None
    revision: int | None = None
    minutes: int = Field(default=25, ge=5, le=180, strict=True)
    kind: Literal["task", "note", "project"] | None = None
    target_id: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    remark: str = Field(default="", max_length=512)


def choices(conn, lid, flags, search="", target_id=None):
    blocked = blocked_folders(lid)
    sources = [
        ("task", tasks, OPEN_TASK),
        ("note", notes, (notes.c.state == "active") & notes.c.folder_id.not_in(blocked)),
    ]
    if flags["projects_enabled"]:
        sources.append(("project", projects, projects.c.status.not_in(("Done", "Cancelled"))))
    result = []
    for kind, table, available in sources:
        q = select(table.c.id, table.c.title).where(table.c.library_id == lid, available)
        if target_id:
            q = q.where(table.c.id == target_id)
        if search:
            q = q.where(table.c.title.contains(search, autoescape=True))
        for key, title in conn.execute(q.order_by(table.c.updated_at.desc(), table.c.id).limit(60)):
            result.append(dict(kind=kind, id=key, title=title))
    return result


def active(conn, lid):
    return conn.execute(select(f).where(f.c.active_library == lid)).mappings().first()


def segments(row):
    return [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in row["segments"]]


def elapsed(spans):
    return sum(int((b - a).total_seconds()) for a, b in spans)


def advance(row, stamp):
    if not row["running_since"]:
        return row
    start = row["running_since"]
    finish = start + timedelta(seconds=row["minutes"] * 60 - elapsed(segments(row)))
    end = min(max(stamp, start), finish)
    values = dict(segments=[*row["segments"], [str(start), str(end)]], running_since=None)
    if end == finish:
        values.update(status="completed", ended_at=end, active_library=None)
    return dict(row, **values)


def persist(tx, row, action, **fields):
    key, revision = row["id"], row["revision"]
    tx.conn.execute(
        update(f)
        .where(f.c.library_id == tx.lid, f.c.id == key)
        .values(**fields, revision=revision + 1)
    )
    tx.event("focus", key, action, revision, revision + 1, at=fields.get("ended_at") or now())
    tx.change("focus", key, revision + 1)


def settle(tx, stamp):
    row = active(tx.conn, tx.lid)
    if not row:
        return
    projected = advance(row, stamp)
    if projected["status"] != "completed":
        return projected
    persist(tx, row, "completed", **{k: v for k, v in projected.items() if v != row[k]})


def guard_disable(tx):
    require(not settle(tx, now()), "FOCUS_ACTIVE", "请先在专注页终止并保留本轮，或放弃本轮。")


def change(tx, cmd, flags):
    stamp = now().replace(microsecond=0)
    row = settle(tx, stamp)
    if cmd.action == "start":
        require(not row, "FOCUS_ACTIVE", "已有活动计时，可继续当前轮或先终止。")
        target = None
        if cmd.kind or cmd.target_id:
            require(cmd.kind and cmd.target_id, "INVALID_INPUT", "请选择绑定对象。", 422)
            targets = choices(tx.conn, tx.lid, flags, target_id=cmd.target_id)
            target = next((x for x in targets if x["kind"] == cmd.kind), None)
            require(target, "NOT_FOUND", "绑定对象不可用，请重新选择。", 404)
        key = uid()
        tx.conn.execute(
            f.insert().values(
                library_id=tx.lid,
                active_library=tx.lid,
                id=key,
                started_at=stamp,
                status="running",
                running_since=stamp,
                revision=1,
                minutes=cmd.minutes,
                segments=[],
                target=target,
                remark="",
            )
        )
        tx.event("focus", key, "start", None, 1)
        tx.change("focus", key, 1)
        return {"id": key}
    if cmd.action == "correct":
        return correct(tx, cmd, stamp)
    if cmd.action == "finish":
        require(not row or row["id"] != cmd.id, "FOCUS_PENDING", "请等待计时结束。")
        return {}
    require(
        row and row["id"] == cmd.id and row["revision"] == cmd.revision,
        "REVISION_CONFLICT",
        "计时状态已变化，请核对当前轮。",
    )
    if cmd.action == "resume":
        require(row["status"] == "paused", "REVISION_CONFLICT", "计时未暂停。")
        persist(tx, row, "resume", status="running", running_since=stamp)
    elif cmd.action == "pause":
        require(row["status"] == "running", "REVISION_CONFLICT", "计时已暂停。")
        persist(
            tx,
            row,
            "pause",
            status="paused",
            running_since=None,
            segments=row["segments"],
        )
    else:
        status = "cancelled" if cmd.action == "cancel" else "stopped"
        persist(
            tx,
            row,
            status,
            status=status,
            ended_at=stamp,
            active_library=None,
            running_since=None,
            segments=row["segments"],
        )
    return {"id": row["id"]}


def correct(tx, cmd, stamp):
    from datetime import UTC

    row = (
        tx.conn.execute(
            select(f).where(
                f.c.library_id == tx.lid, f.c.id == cmd.id, f.c.status.in_(("stopped", "completed"))
            )
        )
        .mappings()
        .first()
    )
    require(
        row and row["revision"] == cmd.revision, "REVISION_CONFLICT", "记录已更新，请重新核对。"
    )

    def parse(value, default):
        if value is None:
            return default
        require(value.tzinfo and 1001 <= value.year <= 9998, "INVALID_INPUT", "请检查库时区。", 422)
        return value.astimezone(UTC).replace(tzinfo=None, microsecond=0)

    a, b = parse(cmd.start, row["started_at"]), parse(cmd.end, row["ended_at"])
    require(a <= b <= stamp, "INVALID_INPUT", "请检查起止时间，结束不可晚于现在。", 422)
    conflict = select(f.c.id).where(
        f.c.library_id == tx.lid,
        f.c.id != cmd.id,
        f.c.status != "cancelled",
        f.c.started_at < b,
        f.c.ended_at.is_(None) | (f.c.ended_at > a),
    )
    require(not tx.conn.scalar(conflict), "FOCUS_OVERLAP", "与其他轮次重叠，请先调整时间。")
    spans = segments(row)
    # 更正外边界，保留原先的暂停区间。不能将一段暂停改成有效时长。
    if a < row["started_at"]:
        spans.insert(0, (a, row["started_at"]))
    if b > row["ended_at"]:
        spans.append((row["ended_at"], b))
    updated = [[str(max(a, x)), str(min(b, y))] for x, y in spans if max(a, x) < min(b, y)]
    persist(
        tx, row, "correct", started_at=a, ended_at=b, segments=updated, remark=cmd.remark.strip()
    )
    return {"id": row["id"]}


def _sessions(conn, lid, left, right, mode):
    fields = [f.c.id, f.c.revision, f.c.started_at, f.c.ended_at, f.c.status,
              f.c.minutes, f.c.running_since, f.c.segments]
    if mode != "totals":
        fields.append(f.c.target)
    if mode == "details":
        fields.append(f.c.remark)
    query = select(*fields).where(
        f.c.library_id == lid, f.c.status != "cancelled", f.c.started_at < right,
        f.c.ended_at.is_(None) | (f.c.ended_at >= left),
    ).order_by(f.c.started_at.desc())
    with conn.execute(query.execution_options(yield_per=128)) as rows:
        yield from rows.mappings()


def summary(conn, library, start, end, *, mode: Literal["report", "details", "totals"] = "report", stamp=None):
    zone = library["timezone"]
    stamp = stamp or now()
    left, right = midnight(start, zone), midnight(end + DAY, zone)
    latest = None
    days = {
        start + DAY * i: dict(day=str(start + DAY * i), seconds=0, completed=0, stopped=0)
        for i in range((end - start).days + 1)
    }
    hours, targets, items = [0] * 24, {}, []
    for raw in _sessions(conn, library["id"], left, right, mode):
        row = advance(raw, stamp)
        if not row["ended_at"]:
            continue
        start_time = local(row["started_at"], zone)
        ended = local(row["ended_at"], zone).date()
        if ended in days:
            days[ended][row["status"]] += 1
        if start_time.date() in days:
            hours[start_time.hour] += 1
        seconds = 0
        spans = segments(row)
        for a, b in spans:
            a, b = max(a, left), min(b, right)
            while a < b:
                day = local(a, zone).date()
                stop = min(b, midnight(day + DAY, zone))
                delta = int((stop - a).total_seconds())
                days[day]["seconds"] += delta
                seconds += delta
                a = stop
        if not seconds and ended not in days:
            continue
        if mode == "totals":
            if latest is None or (row["started_at"], row["id"]) > (latest["started_at"], latest["id"]):
                latest = row
            continue
        target = row["target"] or dict(title="纯专注", id=None, kind=None)
        bucket = targets.setdefault((target["kind"], target["id"]), dict(**target, seconds=0))
        bucket["seconds"] += seconds
        if mode == "details":
            items.append(
                dict(
                    id=row["id"],
                    revision=row["revision"],
                    seconds=seconds,
                    start=iso(row["started_at"]),
                    end=iso(row["ended_at"]),
                    target=target,
                    status=row["status"],
                    remark=row["remark"],
                    total=elapsed(spans),
                )
            )

    totals = {key: sum(d[key] for d in days.values()) for key in ("seconds", "completed", "stopped")}
    totals["starts"] = totals["completed"] + totals["stopped"]
    if mode == "totals":
        return dict(**totals, latest=latest)
    result = dict(
        **totals,
        active_days=sum(d["seconds"] > 0 for d in days.values()),
        hours=hours,
        targets=sorted(targets.values(), key=lambda r: -r["seconds"]),
        days=list(days.values()),
    )
    if mode == "details":
        result["items"] = items
    return result


def snapshot(conn, library, clock, day):
    row = active(conn, library["id"])
    item = None
    if row:
        current = advance(row, clock.as_of.replace(microsecond=0))
        item = dict(
            id=row["id"],
            revision=row["revision"],
            minutes=row["minutes"],
            target=row["target"],
            status=current["status"],
            elapsed=elapsed(segments(current)),
            started_at=iso(row["started_at"]),
        )
    today = clock.today
    week = summary(conn, library, today - DAY * today.weekday(), today, stamp=clock.as_of)
    details = summary(conn, library, day or today, day or today, mode="details", stamp=clock.as_of)
    return dict(active=item, week=week, details=details)
