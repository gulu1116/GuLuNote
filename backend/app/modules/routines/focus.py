"""库头锁内串行控制计时。记录半开区间 [start, stop)，暂停时间永不入账。"""

from datetime import datetime, timedelta
from functools import lru_cache
from itertools import pairwise
from typing import Literal

from pydantic import Field
from sqlalchemy import bindparam, case, literal, select, union_all, update

from app.core.errors import require
from app.core.types import Command, iso, now, uid
from app.modules.notes.read import active_in_tree
from app.modules.notes.schema import notes
from app.modules.projects.schema import projects
from app.modules.tasks.dates import day_range, local, midnight
from app.modules.tasks.read import OPEN_TASK
from app.modules.tasks.schema import tasks
from app.infrastructure.db import library_row
from app.infrastructure.schema import contains_pattern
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


_LID = bindparam("focus_lid")
_TARGETS = {
    "task": (tasks.c, OPEN_TASK),
    "note": (notes.c, active_in_tree(_LID)),
    "project": (projects.c, projects.c.status.not_in(("Done", "Cancelled"))),
}


@lru_cache(maxsize=12)
def _choice_query(kinds, by_id, search):
    """Cache only SQL shapes. Keep the 60-row limit and ordering within each kind."""
    pages = []
    for pos, kind in enumerate(kinds):
        c, live = _TARGETS[kind]
        q = select(literal(pos).label("num"), c.id, c.title).where(c.library_id == _LID, live)
        if search:
            q = q.where(c.title.like(bindparam("phrase"), escape="/"))
        if by_id:
            pages.append(q.where(c.id == bindparam("wanted")))
        else:
            pages.append(q.add_columns(c.updated_at).order_by(c.updated_at.desc(), c.id).limit(60))
    if by_id:
        # IDs are unique within a kind, not across tasks, notes and projects.
        return pages[0] if len(pages) == 1 else union_all(*pages).order_by("num")
    rows = union_all(*pages).subquery().c
    return select(rows.num, rows.id, rows.title).order_by(rows.num, rows.updated_at.desc(), rows.id)


def choices(conn, lid, flags, search="", target_id=None, *, only=None):
    kinds = tuple(
        k for k in _TARGETS
        if (not only or only == k) and (k != "project" or flags["projects_enabled"])
    )
    if not kinds:
        return []
    query = _choice_query(kinds, bool(target_id), bool(search))
    phrase = contains_pattern(search)
    rows = conn.execute(query, dict(focus_lid=lid, wanted=target_id, phrase=phrase))
    return [dict(kind=kinds[i], id=key, title=title) for i, key, title in rows]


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
            targets = choices(tx.conn, tx.lid, flags, target_id=cmd.target_id, only=cmd.kind)
            require(targets, "NOT_FOUND", "绑定对象不可用，请重新选择。", 404)
            target = targets[0]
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

    row = library_row(tx.conn, tx.lid, f, cmd.id, f.c.status.in_(("stopped", "completed")))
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


class _Window:
    """One reporting interval. The timer reads the week and one selected day together."""

    def __init__(self, start, end, zone, *, details=False, totals_only=False):
        self.left, self.right = midnight(start, zone), midnight(end + DAY, zone)
        self.days = {
            d: dict(day=str(d), seconds=0, completed=0, stopped=0) for d in day_range(start, end)
        }
        self.hours = [0] * 24
        self.targets = None if totals_only else {}
        self.latest = None
        self.items = [] if details else None

    def overlaps(self):
        return (f.c.started_at < self.right) & (f.c.ended_at.is_(None) | (f.c.ended_at >= self.left))

    def record(self, row, started, ended, spans, durations):
        if ended in self.days:
            self.days[ended][row["status"]] += 1
        if started.date() in self.days:
            self.hours[started.hour] += 1
        seconds = 0
        for day, duration in durations.items():
            if day in self.days:
                self.days[day]["seconds"] += duration
                seconds += duration
        if not seconds and ended not in self.days:
            return
        if self.targets is None:
            latest = self.latest
            if latest is None or (row["started_at"], row["id"]) > (latest["started_at"], latest["id"]):
                self.latest = row
            return
        target = row["target"] or dict(title="纯专注", id=None, kind=None)
        key = target["kind"], target["id"]
        if key not in self.targets:
            self.targets[key] = dict(**target, seconds=0)
        self.targets[key]["seconds"] += seconds
        if self.items is not None:
            self.items.append(dict(
                id=row["id"], revision=row["revision"], seconds=seconds,
                start=iso(row["started_at"]), end=iso(row["ended_at"]),
                target=target, status=row["status"], remark=row["remark"], total=elapsed(spans),
            ))

    def result(self):
        counts = {k: sum(d[k] for d in self.days.values()) for k in ("seconds", "completed", "stopped")}
        counts["starts"] = counts["completed"] + counts["stopped"]
        if self.targets is None:
            return dict(**counts, latest=self.latest)
        result = dict(
            **counts, active_days=sum(d["seconds"] > 0 for d in self.days.values()),
            hours=self.hours, targets=sorted(self.targets.values(), key=lambda r: -r["seconds"]),
            days=list(self.days.values()),
        )
        if self.items is not None:
            result["items"] = self.items
        return result


def _read(conn, library, stamp, report, detail=None):
    zone = library["timezone"]
    fields = [f.c.id, f.c.revision, f.c.started_at, f.c.ended_at, f.c.status,
              f.c.minutes, f.c.running_since, f.c.segments]
    if report.targets is not None:
        fields.append(f.c.target)
    if report.items is not None:
        fields.append(f.c.remark)
    if detail:
        fields.append(case((detail.overlaps(), f.c.remark)).label("remark"))
    query = select(*fields).where(
        f.c.library_id == library["id"], f.c.status != "cancelled", report.overlaps(),
    ).order_by(f.c.started_at.desc())
    midnights = {}
    with conn.execute(query.execution_options(yield_per=128)) as rows:
        for raw in rows.mappings():
            row = advance(raw, stamp)
            if not row["ended_at"]:
                continue
            started = local(row["started_at"], zone)
            ended = local(row["ended_at"], zone).date()
            spans = segments(row)
            durations = {}
            for start, end in spans:
                a, b = max(start, report.left), min(end, report.right)
                while a < b:
                    day = local(a, zone).date()
                    if day not in midnights:
                        midnights[day] = midnight(day + DAY, zone)
                    stop = min(b, midnights[day])
                    durations[day] = durations.get(day, 0) + int((stop - a).total_seconds())
                    a = stop
            report.record(row, started, ended, spans, durations)
            if detail and row["remark"] is not None:
                detail.record(row, started, ended, spans, durations)


def summary(conn, library, start, end, *, totals_only=False):
    stamp = now()
    report = _Window(start, end, library["timezone"], totals_only=totals_only)
    _read(conn, library, stamp, report)
    return report.result()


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
    day = day or today
    start, zone = today - DAY * today.weekday(), library["timezone"]
    week = _Window(start, today, zone)
    details = _Window(day, day, zone, details=True) if day in week.days else None
    _read(conn, library, clock.as_of, week, details)
    # MySQL's order within a tied second depends on the range being sorted.
    if details is None or (
        len(week.days) > 1 and any(a["start"] == b["start"] for a, b in pairwise(details.items))
    ):
        details = _Window(day, day, zone, details=True)
        _read(conn, library, clock.as_of, details)
    return dict(active=item, week=week.result(), details=details.result())
