"""计划版本和暂停区间均按库日。打卡唯一键是目标、日期。"""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, timedelta
import re
from typing import Literal
from pydantic import Field
from sqlalchemy import case, delete, func, null, select, update
from sqlalchemy.dialects.mysql import insert

from app.core.errors import require
from app.core.types import Command, digest, uid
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


def rows(conn, lid, *scope, columns=(h,)):
    query = select(*columns).where(h.c.library_id == lid, *scope).order_by(h.c.position, h.c.id)
    return conn.execute(query).mappings().all()


def records(conn, lid, *scope, visible=()):
    """Retain check dates for streaks, and remarks only for rendered calendar cells."""
    data = defaultdict(dict)
    remark = case((c.c.day.in_(visible), c.c.remark)) if visible else null()
    query = select(c.c.habit_id, c.c.day, remark).where(c.c.library_id == lid, *scope)
    with conn.execute(query.execution_options(yield_per=512)) as result:
        for key, day, note in result:
            data[key][day] = note
    return data


def planned_days(row, start, end):
    """Yield scheduled dates, jumping to the first possible day after each pause."""
    day = row["start_day"] if start < row["start_day"] else start
    if row["end_day"] and end > row["end_day"]:
        end = row["end_day"]
    while day <= end:
        key = day.isoformat()
        for pause, resume in row["breaks"]:
            if pause <= key and (not resume or key < resume):
                if not resume or resume > end.isoformat():
                    return
                # Keep the original string comparison for stored boundaries.
                rest = range(day.toordinal() + 1, end.toordinal() + 1)
                first = bisect_left(rest, resume, key=lambda d: date.fromordinal(d).isoformat())
                day = date.fromordinal(rest[first])
                break
        else:
            for rule in reversed(row["rules"]):
                if rule["from"] <= key:
                    if day.weekday() in rule["weekdays"]:
                        yield day
                    break
            if day == end:
                return
            day += DAY


def planned(row, day):
    return any(planned_days(row, day, day))


def streaks(row, checked, end, today):
    current = longest = 0
    last = None
    end = min(end, row["end_day"] or end)

    def missed(until):
        # One missed planned day breaks a run. Ignore unscheduled days and unfinished today.
        return last and last < until and any(planned_days(row, last + DAY, until))

    for day in sorted(checked):
        if day > end:
            break
        if not planned(row, day):
            continue
        if missed(day - DAY):
            current = 0
        current += 1
        longest = max(longest, current)
        last = day
    if missed(min(end, today - DAY)):
        current = 0
    return dict(current=current, longest=longest, last_day=str(last) if last else None)


def _summary(goals, checks, start, end, today, *, totals_only=False):
    days = {d: {"day": d.isoformat(), "done": 0, "due": 0} for d in day_range(start, end)}
    targets = []
    for row in goals:
        key = row["id"]
        checked = checks[key]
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
    goals = rows(conn, lid)
    scope = c.c.day.between(start, end) if totals_only else c.c.day <= end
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
    goals = rows(conn, lid)
    days = list(day_range(week, week + DAY * 6))
    calendar = list(day_range(month, (month + DAY * 32).replace(day=1) - DAY))
    visible = {*calendar, *days, today}
    checks = records(conn, lid, visible=visible) if goals else {}
    info = _summary(goals, checks, today - DAY * today.weekday(), today, today)
    targets = info.pop("targets")
    refs = diary_refs(conn, lid) if any(r["status"] == "archived" for r in goals) else {}
    for row, stats in zip(goals, targets):
        history = checks[row["id"]]
        stats.update(
            icon=row["icon"],
            remark=row["remark"],
            status=row["status"],
            end_day=str(row["end_day"]) if row["end_day"] else None,
            revision=row["revision"],
            rule=row["rules"][-1],
            cells={str(d): history.get(d) for d in visible if planned(row, d)},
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
        if cmd.id is None or not cmd.id.isascii():
            # MySQL cannot compare a Unicode parameter with this ASCII column.
            goals = ()
        elif cmd.action in ("up", "down"):
            goals = rows(tx.conn, tx.lid, columns=(h.c.id, h.c.position, h.c.revision))
        else:
            goals = rows(tx.conn, tx.lid, h.c.id == cmd.id)
        # The original command matched IDs exactly, including any trailing spaces.
        row = next((r for r in goals if r["id"] == cmd.id), None)
        require(row, "NOT_FOUND", "目标已不存在。", 404)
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
    if cmd.action != "create":
        require(row["revision"] == cmd.revision, "REVISION_CONFLICT", "目标已变化，请核对后再试。")
    if cmd.action in ("create", "edit"):
        start = row["start_day"] if cmd.action == "edit" else (cmd.start_day or today)
        end = cmd.end_day
        require(
            cmd.title.strip()
            and 1900 <= start.year < 9999
            and (not end or start <= end and end.year < 9999)
            and set(cmd.weekdays) <= set(range(7)),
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
        days = sorted(set(cmd.weekdays))
        fields = dict(
            title=cmd.title.strip(),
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
    elif cmd.action in ("up", "down"):
        other = goals.index(row) + (1 if cmd.action == "down" else -1)
        require(0 <= other < len(goals), "INVALID_INPUT", "已在列表边界。", 422)
        target = goals[other]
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
    goals = rows(tx.conn, tx.lid)
    checks = records(tx.conn, tx.lid, c.c.day == day)
    for row in goals:
        if planned(row, day):
            title = re.sub(r"([^\w\s])", r"\\\1", " ".join(row["title"].split()))
            status = "已完成" if row["id"] in checks else "待完成"
            lines[row["id"]] = f"- {status} · {title}"
    title = "## 今日打卡"
    match = re.search(r"^## 今日打卡\n\n.*?\n\n---$", body, re.M | re.S)
    if old:
        # 手工改写、移动入代码块、同名重复时不触碰原文。
        from app.modules.notes.document_parser import parser

        require(
            match
            and body.count(title) == 1
            and old["note"] == note["id"]
            and digest(match[0]) == old["hash"]
            and any(
                t.type == "heading_open" and t.map[0] == body.count("\n", 0, match.start())
                for t in parser.parse(body)
            ),
            "CHECK_SOURCE",
            "日记中的打卡块已修改，已保留原文。",
        )
        existing = {r["id"] for r in goals}
        for hid, line in zip(old["ids"], match[0].splitlines()[2:-2]):
            if hid not in existing:
                lines[hid] = line
    else:
        require(title not in body, "CHECK_SOURCE", "已有同名段落，已保留原文。")
    block = title + "\n\n" + ("\n".join(lines.values()) or "无计划") + "\n\n---"
    text = (
        body[: match.start()] + block + body[match.end() :]
        if match
        else body + "\n\n" + block + "\n"
    )
    if text != body:
        diary.save_body(tx, note, text)
    store(tx, key, dict(note=note["id"], hash=digest(block), ids=list(lines)))
    return {"id": note["id"]}
