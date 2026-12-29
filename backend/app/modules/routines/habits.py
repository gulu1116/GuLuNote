"""计划版本和暂停区间均按库日。打卡唯一键是目标、日期。"""

from collections import defaultdict
from datetime import date, timedelta
import re
from typing import Literal
from pydantic import Field
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.mysql import insert

from app.core.errors import require
from app.core.types import Command, digest, uid
from app.modules.captures import diary
from app.modules.notes import service as notes
from app.modules.projects.schema import areas
from app.modules.tasks.dates import midnight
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


def rows(conn, lid):
    return (
        conn.execute(select(h).where(h.c.library_id == lid).order_by(h.c.position, h.c.id))
        .mappings()
        .all()
    )


def records(conn, lid):
    data = defaultdict(dict)
    for key, day, note in conn.execute(
        select(c.c.habit_id, c.c.day, c.c.remark).where(c.c.library_id == lid)
    ):
        data[key][day] = note
    return data


def planned(row, day):
    if day < row["start_day"] or row["end_day"] and day > row["end_day"]:
        return False
    key = str(day)
    if any(a <= key and (not b or key < b) for a, b in row["breaks"]):
        return False
    return day.weekday() in next(r["weekdays"] for r in reversed(row["rules"]) if r["from"] <= key)


def span(start, end):
    return (start + DAY * i for i in range((end - start).days + 1))


def summary(conn, library, start, end, *, clock=None, data=None):
    from app.modules.tasks.dates import Clock

    today = (clock or Clock.read(conn, library)).today
    goals, checks = data if data else (rows(conn, library["id"]), records(conn, library["id"]))
    end = min(end, today)
    days = {d: dict(day=str(d), done=0, due=0) for d in span(start, end)}
    targets = []
    for row in goals:
        key = row["id"]
        due = done = current = longest = 0
        last = None
        # 未计划日不清空连续次数，今天尚未结束时也保留昨天的连续数。
        for day in span(row["start_day"], min(end, row["end_day"] or end)):
            if not planned(row, day):
                continue
            hit = day in checks[key]
            if day in days:
                due += 1
                done += hit
                days[day]["due"] += 1
                days[day]["done"] += hit
            if hit:
                current += 1
                longest = max(longest, current)
                last = str(day)
            elif day < today:
                current = 0
        targets.append(
            dict(
                id=key,
                title=row["title"],
                start_day=str(row["start_day"]),
                area_id=row["area_id"],
                due=due,
                done=done,
                current=current,
                longest=longest,
                last_day=last,
            )
        )
    return dict(
        done=sum(t["done"] for t in targets),
        due=sum(t["due"] for t in targets),
        full_days=sum(0 < d["due"] == d["done"] for d in days.values()),
        days=list(days.values()),
        targets=targets,
    )


def diary_refs(conn, lid):
    refs = defaultdict(list)
    for key, data in conn.execute(
        select(p.c.kind, p.c.data).where(p.c.library_id == lid, p.c.kind.like("day/%"))
    ):
        for hid in data["ids"]:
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
    goals, checks = rows(conn, lid), records(conn, lid)
    info = summary(
        conn, library, today - DAY * today.weekday(), today, clock=clock, data=(goals, checks)
    )
    days = list(span(week, week + DAY * 6))
    calendar = list(span(month, (month + DAY * 32).replace(day=1) - DAY))
    targets = []
    refs = diary_refs(conn, lid) if any(r["status"] == "archived" for r in goals) else {}
    for row, stats in zip(goals, info["targets"]):
        key = row["id"]
        cells = {}
        for d in {*calendar, *days, today}:
            if planned(row, d):
                cells[str(d)] = checks[key].get(d)
        targets.append(
            {
                **stats,
                "icon": row["icon"],
                "remark": row["remark"],
                "status": row["status"],
                "end_day": str(row["end_day"]) if row["end_day"] else None,
                "revision": row["revision"],
                "rule": row["rules"][-1],
                "cells": cells,
                "impact": impact(row, checks, refs) if row["status"] == "archived" else None,
            }
        )
    groups = None
    if flags["projects_enabled"]["value"]:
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
        period=flags["period_enabled"]["value"],
        diary=prefs(conn, lid) or "off",
        week={k: v for k, v in info.items() if k != "targets"},
    )


def change(tx, cmd, clock, flags):
    today = clock.today
    goals = rows(tx.conn, tx.lid)
    if cmd.action == "settings":
        require(
            cmd.diary == "off" or flags["period_enabled"]["value"],
            "FEATURE_DISABLED",
            "请先开启周期笔记。",
            403,
        )
        store(tx, "diary", cmd.diary)
        return {}
    row = next((r for r in goals if r["id"] == cmd.id), None)
    if cmd.action != "create":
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
                flags["projects_enabled"]["value"]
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
            tx.conn.execute(
                h.insert().values(
                    **fields,
                    id=key,
                    library_id=tx.lid,
                    status="active",
                    revision=1,
                    rules=[{"from": str(start), "weekdays": days}],
                    breaks=[],
                    position=goals[-1]["position"] + 1 if goals else 0,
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
            == impact(row, records(tx.conn, tx.lid), diary_refs(tx.conn, tx.lid))["preview"],
            "PREVIEW_REQUIRED",
            "请先归档并核对清除范围。",
        )
        from app.modules.ai.sources import invalidate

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
        mode = prefs(tx.conn, tx.lid) if flags["period_enabled"]["value"] else None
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
        flags["period_enabled"]["value"] and mode in ("ask", "existing"),
        "FEATURE_DISABLED",
        "请先开启周期笔记和写入日记。",
        403,
    )
    day = cmd.day
    require(
        day <= clock.today
        and (diary.binding(tx.conn, tx.lid, day) or mode == "ask" and cmd.create),
        "PREVIEW_REQUIRED",
        "请确认是否为这一天创建日记。",
    )
    binding = diary.open_day(tx, day)
    note = notes.get(tx.conn, tx.lid, binding["note_id"])
    body = note["markdown"]
    key = "day/" + str(day)
    old = prefs(tx.conn, tx.lid, key)
    lines = {}
    goals = rows(tx.conn, tx.lid)
    checks = records(tx.conn, tx.lid)
    for row in goals:
        if planned(row, day):
            title = re.sub(r"([^\w\s])", r"\\\1", " ".join(row["title"].split()))
            status = "已完成" if day in checks[row["id"]] else "待完成"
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
