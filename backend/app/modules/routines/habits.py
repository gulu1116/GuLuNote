"""计划版本和暂停区间均按库日。打卡唯一键是目标、日期。"""

from bisect import bisect_left
from operator import itemgetter
from collections import defaultdict
from datetime import date, timedelta
from typing import Literal
from pydantic import Field
from sqlalchemy import asc, bindparam, case, delete, desc, func, null, select, update
from sqlalchemy.dialects.mysql import insert

from app.core.errors import require
from app.core.types import Command, digest, uid
from app.infrastructure.db import library_row
from app.modules.ai.withdrawal import invalidate
from app.modules.captures import diary
from app.modules.projects.schema import areas
from app.modules.tasks.dates import Clock, day_range, midnight
from .schema import habits as h, habit_checks as c, routine_preferences as p

DAY = timedelta(days=1)


class Habit(Command):
    action: Literal[
        "create", "edit", "pause", "archive", "resume", "up", "down", "purge", "check", "settings"
    ]
    id: str | None = None
    revision: int | None = None
    title: str = Field("", max_length=128)
    icon: str = Field("", max_length=12)
    remark: str = Field("", max_length=512)
    area_id: str | None = None
    start_day: date | None = None
    end_day: date | None = None
    weekdays: list[int] = Field(default=list(range(7)), min_length=1, max_length=7)
    day: date | None = None
    done: bool | None = None
    diary: Literal["off", "existing", "ask"] = "off"
    preview: str | None = None


class Journal(Command):
    day: date
    create: bool = False


def prefs(conn, lid, key="diary"):
    return conn.scalar(select(p.c.data).where(p.c.library_id == lid, p.c.kind == key))


def store(tx, key, data):
    tx.conn.execute(
        insert(p).values(library_id=tx.lid, kind=key, data=data).on_duplicate_key_update(data=data)
    )


_ORDER = (h.c.position, h.c.id)
_SCHEDULE = (h.c.id, h.c.start_day, h.c.end_day, h.c.rules, h.c.breaks)


def _goals(lid, *columns):
    return select(*columns).where(h.c.library_id == lid).order_by(*_ORDER)


def schedules(start, end, *details):
    """Select overlapping schedules, inclusive. Callers add library and visibility filters."""
    return select(*_SCHEDULE, *details).where(
        h.c.start_day <= end, h.c.end_day.is_(None) | (h.c.end_day >= start),
    )


def _neighbor_query(up):
    """Read the selected row first, then at most one neighbor in index order."""
    anchor = h.alias()
    left, right = (h.c, anchor.c) if up else (anchor.c, h.c)
    # Explicit ranges let MySQL seek to the position even at the end of a long list.
    within = (left.position < right.position) | (
        (left.position == right.position) & (left.id <= right.id)
    )
    return select(h.c.id, h.c.position, h.c.revision).join(
        anchor, anchor.c.library_id == h.c.library_id
    ).where(
        h.c.library_id == bindparam("lid"), anchor.c.id == bindparam("anchor"), within,
    ).order_by(*map(desc if up else asc, _ORDER)).limit(2)


_MOVES = {"up": _neighbor_query(True), "down": _neighbor_query(False)}


def records(conn, lid, *scope, visible=()):
    """Retain check dates for streaks, and remarks only for rendered calendar cells."""
    data = defaultdict(dict)
    remark = case((c.c.day.in_(visible), c.c.remark)) if visible else null()
    query = select(c.c.habit_id, c.c.day, remark).where(c.c.library_id == lid, *scope)
    with conn.execute(query.execution_options(yield_per=512)) as result:
        for key, day, note in result:
            data[key][day] = note
    return data


def planned_days(row, start, end, *, checks=None):
    """Yield scheduled days. For streaks only the first miss between checks matters."""
    day = row["start_day"] if start < row["start_day"] else start
    if row["end_day"] and end > row["end_day"]:
        end = row["end_day"]
    if day > end:
        return
    rules, weekdays = [], ()
    key = day.isoformat()
    # The last matching rule wins, including when older entries are out of order.
    for rule in reversed(row["rules"]):
        if rule["from"] <= key:
            weekdays = rule["weekdays"]
            break
        if day < end and (not rules or rule["from"] < rules[-1]["from"]):
            rules.append(rule)
    pauses = [p for p in row["breaks"] if not p[1] or key < p[1]]
    if len(pauses) > 1:
        pauses.sort(key=itemgetter(0), reverse=True)
    while day <= end:
        if pauses or rules:
            key = day.isoformat()
        while pauses and pauses[-1][0] <= key:
            _, resume = pauses.pop()
            if not resume or resume > end.isoformat():
                return
            if key < resume:
                # Keep legacy boundaries as strings, even those with time suffixes.
                rest = range(day.toordinal() + 1, end.toordinal() + 1)
                first = bisect_left(rest, resume, key=lambda d: date.fromordinal(d).isoformat())
                day = date.fromordinal(rest[first])
                key = day.isoformat()
        while rules and rules[-1]["from"] <= key:
            weekdays = rules.pop()["weekdays"]
        if day.weekday() in weekdays:
            yield day
            if checks:
                i = bisect_left(checks, day)
                if i == len(checks):
                    return
                if checks[i] > day:
                    day = checks[i]
                    continue
        if day == end:
            return
        day += DAY


def planned(row, day):
    return any(planned_days(row, day, day))


def streaks(row, checked, end, today):
    current = longest = 0
    last = None
    if checked:
        hits = sorted(checked)
        for day in planned_days(row, hits[0], end, checks=hits):
            if day in checked:
                current += 1
                longest = max(longest, current)
                last = day
            elif day < today:
                current = 0
    return dict(current=current, longest=longest, last_day=str(last) if last else None)


def _summary(goals, checks, start, end, today, *, totals_only=False):
    days = {d: {"day": d.isoformat(), "done": 0, "due": 0} for d in day_range(start, end)}
    targets = []
    for row in goals:
        key = row["id"]
        checked = checks.get(key, ())
        due = done = 0
        for day in planned_days(row, start, end):
            hit = day in checked
            due += 1
            done += hit
            cell = days[day]
            cell["due"] += 1
            cell["done"] += hit
        if not totals_only:
            targets.append(dict(
                id=key, title=row["title"], start_day=str(row["start_day"]), area_id=row["area_id"],
                due=due, done=done, **streaks(row, checked, end, today),
            ))
    return dict(
        done=sum(d["done"] for d in days.values()),
        due=sum(d["due"] for d in days.values()),
        full_days=sum(0 < d["due"] == d["done"] for d in days.values()),
        days=list(days.values()),
        targets=targets,
    )


def summary(conn, lid, zone, start, end, *, totals_only=False):
    today = Clock(zone).today
    end = min(end, today)
    if totals_only:
        # Period totals have no per-target history or display order.
        query = schedules(start, end).where(h.c.library_id == lid)
        scope = c.c.day.between(start, end)
    else:
        query = _goals(lid, *_SCHEDULE, h.c.title, h.c.area_id)
        scope = c.c.day <= end
    goals = conn.execute(query).mappings().all()
    checks = records(conn, lid, scope) if goals else {}
    return _summary(goals, checks, start, end, today, totals_only=totals_only)


def diary_refs(conn, lid):
    refs = defaultdict(list)
    for key, ids in conn.execute(
        select(p.c.kind, p.c.data["ids"]).where(p.c.library_id == lid, p.c.kind.like("day/%"))
    ):
        for hid in ids:
            refs[hid].append(key[4:])
    return refs


def impact(row, checks, refs):
    days = sorted(map(str, checks[row["id"]]))
    dates = sorted(refs[row["id"]])
    return dict(
        count=len(days), dates=dates, preview=digest([row["id"], row["revision"], days, dates])
    )


def snapshot(conn, library, clock, flags, week, month):
    today = clock.today
    week = week or today
    week -= DAY * week.weekday()
    require(week <= today, "INVALID_DATE", "尚未到这一周。", 422)
    month = (month or today).replace(day=1)
    lid = library["id"]
    goals = conn.execute(_goals(lid, h)).mappings().all()
    days = list(day_range(week, week + DAY * 6))
    calendar = list(day_range(month, (month + DAY * 32).replace(day=1) - DAY))
    visible = {*calendar, *days, today}
    intervals = []
    for day in sorted(visible):
        if intervals and day - intervals[-1][1] == DAY:
            intervals[-1][1] = day
        else:
            intervals.append([day, day])
    checks = records(conn, lid, visible=visible) if goals else {}
    info = _summary(goals, checks, today - DAY * today.weekday(), today, today)
    targets = info.pop("targets")
    refs = diary_refs(conn, lid) if any(r["status"] == "archived" for r in goals) else {}
    for row, stats in zip(goals, targets):
        history = checks.get(row["id"], {})
        scheduled = {d for first, last in intervals for d in planned_days(row, first, last)}
        stats.update(
            icon=row["icon"],
            remark=row["remark"],
            status=row["status"],
            end_day=str(row["end_day"]) if row["end_day"] else None,
            revision=row["revision"],
            rule=row["rules"][-1],
            cells={str(d): history.get(d) for d in visible if d in scheduled},
            impact=impact(row, checks, refs) if row["status"] == "archived" else None,
        )
    groups = None
    if flags["projects_enabled"]:
        groups = [
            dict(id=k, title=t)
            for k, t in conn.execute(
                select(areas.c.id, areas.c.title)
                .where(areas.c.library_id == lid, areas.c.status != "Archived")
                .order_by(areas.c.title)
            )
        ]
    return dict(
        days=list(map(str, days)),
        calendar=list(map(str, calendar)),
        targets=targets,
        areas=groups,
        period=flags["period_enabled"],
        diary=prefs(conn, lid) or "off",
        week=info,
    )


def change(tx, cmd, clock, flags):
    today = clock.today
    if cmd.action == "settings":
        require(
            cmd.diary == "off" or flags["period_enabled"],
            "FEATURE_DISABLED",
            "请先开启周期笔记。",
            403,
        )
        store(tx, "diary", cmd.diary)
        return {}
    if cmd.action != "create":
        # The DB uses ASCII IDs and may ignore trailing spaces. Match commands exactly.
        if cmd.id is None or not cmd.id.isascii():
            row = None
        elif cmd.action in _MOVES:
            where = {"lid": tx.lid, "anchor": cmd.id}
            goals = tx.conn.execute(_MOVES[cmd.action], where).mappings().all()
            row = goals[0] if goals else None
        else:
            row = library_row(tx.conn, tx.lid, h, cmd.id)
        require(row and row["id"] == cmd.id, "NOT_FOUND", "目标已不存在。", 404)
        if cmd.action == "check":
            day = cmd.day
            require(
                day and day <= today and planned(row, day) and cmd.done is not None,
                "INVALID_DATE",
                "只能打卡已到的计划日。",
                422,
            )
            condition = (c.c.library_id == tx.lid) & (c.c.habit_id == cmd.id) & (c.c.day == day)
            previous = tx.conn.scalar(select(c.c.remark).where(condition))
            if previous == (cmd.remark if cmd.done else None):
                return {"diary": "off"}
        require(row["revision"] == cmd.revision, "REVISION_CONFLICT", "目标已变化，请核对后再试。")
    if cmd.action in ("create", "edit"):
        start = row["start_day"] if cmd.action == "edit" else (cmd.start_day or today)
        end = cmd.end_day
        title = cmd.title.strip()
        weekdays = set(cmd.weekdays)
        require(
            title
            and 1900 <= start.year < 9999
            and (not end or start <= end and end.year < 9999)
            and weekdays.issubset(range(7)),
            "INVALID_INPUT",
            "请检查名称、日期和每周计划。",
            422,
        )
        if cmd.area_id and (cmd.action == "create" or cmd.area_id != row["area_id"]):
            require(
                flags["projects_enabled"]
                and tx.conn.scalar(
                    select(areas.c.id).where(
                        areas.c.library_id == tx.lid,
                        areas.c.status != "Archived",
                        areas.c.id == cmd.area_id,
                    )
                ),
                "NOT_FOUND",
                "请选择在用领域。",
                404,
            )
        days = sorted(weekdays)
        fields = dict(
            title=title,
            remark=cmd.remark.strip(),
            icon=cmd.icon.strip(),
            area_id=cmd.area_id,
            start_day=start,
            end_day=end,
        )
        if cmd.action == "create":
            key = uid()
            position = tx.conn.scalar(
                select(func.coalesce(func.max(h.c.position), -1) + 1).where(h.c.library_id == tx.lid)
            )
            tx.conn.execute(
                h.insert().values(
                    **fields,
                    id=key,
                    library_id=tx.lid,
                    status="active",
                    revision=1,
                    rules=[{"from": str(start), "weekdays": days}],
                    breaks=[],
                    position=position,
                )
            )
            tx.event("habit", key, "create", None, 1)
            tx.change("habit", key, 1)
            return {"id": key}
        if end != row["end_day"]:
            require(
                (not end or end >= today) and (not row["end_day"] or row["end_day"] >= today),
                "INVALID_DATE",
                "不能改变已结束的历史计划。",
                422,
            )
        if row["rules"][-1]["weekdays"] != days:
            effective = max(cmd.day or today + DAY, start)
            require(
                effective > today and (not end or effective <= end),
                "INVALID_DATE",
                "新频率请选明天起的计划日期。",
                422,
            )
            fields["rules"] = [r for r in row["rules"] if r["from"] < str(effective)]
            fields["rules"].append({"from": str(effective), "weekdays": days})
    elif cmd.action in _MOVES:
        require(len(goals) == 2, "INVALID_INPUT", "已在列表边界。", 422)
        target = goals[1]
        tx.conn.execute(
            update(h)
            .where(h.c.id == target["id"])
            .values(position=row["position"], revision=target["revision"] + 1)
        )
        tx.change("habit", target["id"], target["revision"] + 1)
        fields = {"position": target["position"]}
    elif cmd.action == "purge":
        require(
            row["status"] == "archived"
            and cmd.preview
            == impact(row, records(tx.conn, tx.lid, c.c.habit_id == cmd.id), diary_refs(tx.conn, tx.lid))["preview"],
            "PREVIEW_REQUIRED",
            "请先归档并核对清除范围。",
        )
        invalidate(tx, "habit", [cmd.id])
        tx.conn.execute(delete(c).where(c.c.library_id == tx.lid, c.c.habit_id == cmd.id))
        tx.conn.execute(delete(h).where(h.c.library_id == tx.lid, h.c.id == cmd.id))
    elif cmd.action == "check":
        fields = {}
        if cmd.done:
            tx.conn.execute(
                insert(c)
                .values(library_id=tx.lid, habit_id=cmd.id, day=day, remark=cmd.remark)
                .on_duplicate_key_update(remark=cmd.remark)
            )
        else:
            tx.conn.execute(delete(c).where(condition))
    else:
        breaks = list(row["breaks"])
        status = {"pause": "paused", "resume": "active", "archive": "archived"}[cmd.action]
        if row["status"] == "active":
            require(status != "active", "INVALID_INPUT", "目标已在用。", 422)
            checked = tx.conn.scalar(
                select(c.c.day).where(
                    c.c.library_id == tx.lid, c.c.habit_id == cmd.id, c.c.day == today
                )
            )
            breaks.append([str(today + DAY if checked else today), None])
        elif status == "active":
            a, _ = breaks.pop()
            if a < str(today):
                breaks.append([a, str(today)])
        else:
            require(
                row["status"] == "paused" and status == "archived",
                "INVALID_INPUT",
                "请先恢复。",
                422,
            )
        fields = dict(status=status, breaks=breaks)
    rev = row["revision"] + 1
    if cmd.action != "purge":
        tx.conn.execute(
            update(h)
            .where(h.c.library_id == tx.lid, h.c.id == cmd.id)
            .values(**fields, revision=rev)
        )
    tx.change("habit", cmd.id, rev, "delete" if cmd.action == "purge" else "upsert")
    if cmd.action == "check":
        tx.event(
            "habit",
            cmd.id,
            "check" if cmd.done else "uncheck",
            row["revision"],
            rev,
            delta=dict(area_id=row["area_id"], day=str(day)),
            at=midnight(day, clock.timezone),
        )
        mode = prefs(tx.conn, tx.lid) if flags["period_enabled"] else None
        if mode in ("ask", "existing"):
            if diary.binding(tx.conn, tx.lid, day):
                return {"diary": "write"}
            if mode == "ask":
                return {"diary": "ask"}
    else:
        tx.event("habit", cmd.id, cmd.action, row["revision"], rev)
    return {"diary": "off"}


def journal(tx, cmd, clock, flags):
    mode = prefs(tx.conn, tx.lid)
    require(
        flags["period_enabled"] and mode in ("ask", "existing"),
        "FEATURE_DISABLED",
        "请先开启周期笔记和写入日记。",
        403,
    )
    day = cmd.day
    opened = diary.edit_day(tx, day, create=mode == "ask" and cmd.create) if day <= clock.today else None
    require(opened, "PREVIEW_REQUIRED", "请确认是否为这一天创建日记。")
    _, note = opened
    body = note["markdown"]
    key = "day/" + str(day)
    old = prefs(tx.conn, tx.lid, key)
    lines = {}
    checked = select(c.c.habit_id).where(
        c.c.library_id == tx.lid, c.c.habit_id == h.c.id, c.c.day == day,
    ).exists()
    query = _goals(tx.lid, *_SCHEDULE, h.c.title, checked.label("checked"))
    existing = set()
    with tx.conn.execute(query.execution_options(yield_per=512)) as goals:
        for row in goals.mappings():
            if old:
                existing.add(row["id"])
            if planned(row, day):
                status = "已完成" if row["checked"] else "待完成"
                lines[row["id"]] = diary.summary_line(status, row["title"])
    title = "## 今日打卡"
    match = None
    if old:
        if old["note"] == note["id"]:
            match = diary.intact_summary(body, title, old["hash"])
        require(match, "CHECK_SOURCE", "日记中的打卡块已修改，已保留原文。")
        for hid, line in zip(old["ids"], match[0].splitlines()[2:-2]):
            if hid not in existing:
                lines[hid] = line
    else:
        require(title not in body, "CHECK_SOURCE", "已有同名段落，已保留原文。")
    block = diary.summary_block(title, lines.values(), "无计划")
    diary.write_summary(tx, note, block, match)
    store(tx, key, dict(note=note["id"], hash=digest(block), ids=list(lines)))
    return {"id": note["id"]}
