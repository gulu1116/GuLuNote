"""Opt-in global answers about named modules, without following links to other objects."""

from datetime import date, timedelta
from itertools import zip_longest
from urllib.parse import urlsplit

from sqlalchemy import func, select

from app.core.types import digest
from app.modules.notes.service import setting
from app.modules.occasions.schema import occasions
from app.modules.projects.schema import areas
from app.modules.resources.schema import clips, outcomes
from app.modules.routines import focus, habits
from app.modules.routines.schema import habit_checks, habits as goals
from app.modules.tasks.dates import midnight
from . import retrieval

MODULES = {
    "occasion": ("occasions", "纪念日", ("纪念日", "倒数日", "倒计时", "生日", "周年")),
    "habit": ("habits", "习惯打卡", ("习惯", "打卡", "坚持了")),
    "focus": ("focus", "专注", ("专注", "番茄钟", "番茄时间")),
    "clip": ("clips", "剪藏", ("剪藏", "稍后读", "待读", "阅读进度", "未读文章")),
    "outcome": (None, "成果", ("交付物", "成果", "已交付")),
    "area": ("projects", "领域", ("领域", "项目分区")),
}
SOURCE_KINDS = set(MODULES)
DAY = timedelta(days=1)


def _enabled(tx, kind):
    feature = MODULES[kind][0]
    return not feature or setting(
        tx.conn, tx.lid, feature + "_enabled", bool(tx.library.get("action_defaults"))
    )


def _item(kind, row, text, **meta):
    title = row["title"]
    meta.setdefault("partial", False)
    return dict(
        note_id=None,
        source_kind=kind,
        source_id=row["id"],
        source_revision=row["revision"],
        content_hash=digest([kind, row["id"], str(row["revision"]), title, text, meta]),
        title=title,
        path_json=[MODULES[kind][1]],
        metadata_json=meta,
        anchor="",
        state="active",
        excerpt=text,
    )


def _focus(tx, start, end):
    # Use the report's exact midnight splits and pauses. Never expose linked target snapshots.
    zone = setting(tx.conn, tx.lid, "timezone", tx.library["timezone"])
    data = focus.summary(tx.conn, dict(id=tx.lid, timezone=zone), start, end - DAY, details=True)
    if not data["items"]:
        return []
    latest = max(data["items"], key=lambda r: (r["start"], r["id"]))
    title = f"专注记录 · {start}" + (f" 至 {end - DAY}" if end - start > DAY else "")
    minutes, seconds = divmod(data["seconds"], 60)
    text = (
        f"{title}（{zone}）\n有效专注 {minutes} 分 {seconds} 秒，"
        f"完成 {data['completed']} 轮，提前终止 {data['stopped']} 轮。"
    )
    return [_item("focus", dict(latest, title=title), text, start=str(start), end=str(end))]


def _habits(tx, rows, start, end, today):
    checked = {}
    for hid, day in tx.conn.execute(
        select(habit_checks.c.habit_id, habit_checks.c.day).where(
            habit_checks.c.library_id == tx.lid,
            habit_checks.c.habit_id.in_([r["id"] for r in rows]),
            habit_checks.c.day >= start,
            habit_checks.c.day < end,
        )
    ):
        checked.setdefault(hid, set()).add(day)
    result = []
    for row in rows:
        days = [d for d in habits.span(start, end - DAY) if habits.planned(row, d)]
        hits = [d for d in days if d in checked.get(row["id"], ())]
        due = sum(d <= today for d in days)
        state = "暂停中" if row["status"] == "paused" else "启用"
        text = (
            f"习惯：{row['title']}（{state}）\n{start} 至 {end - DAY} 计划 {len(days)} 天，"
            f"截至 {today} 应打卡 {due} 天，已打卡 {len(hits)} 天。"
        )
        if hits:
            text += "\n最近打卡日期：" + "、".join(map(str, hits[-31:]))
        result.append(
            _item(
                "habit",
                row,
                text,
                start=str(start),
                end=str(end),
                today=str(today),
                partial=len(hits) > 31,
            )
        )
    return result


def _rows(tx, kind, ident, question, limit, start, end):
    if kind == "occasion":
        table = occasions
        query = select(
            table.c.id,
            table.c.revision,
            table.c.title,
            table.c.target_date,
            table.c.mode,
            table.c.recurrence,
        ).where(table.c.state == "active")
    elif kind == "habit":
        table = goals
        query = select(table).where(
            table.c.status != "archived",
            table.c.start_day < end,
            table.c.end_day.is_(None) | (table.c.end_day >= start),
        )
    elif kind == "area":
        table = areas
        query = select(table).where(table.c.status == "Doing")
    elif kind == "clip":
        table = clips
        query = select(
            table.c.id,
            table.c.title,
            table.c.revision,
            table.c.url,
            table.c.media,
            table.c.author,
            table.c.progress,
            table.c.status,
            func.left(table.c.excerpt, 1501).label("body"),
        ).where(table.c.archived.is_(False), table.c.note_id.is_(None), table.c.asset_id.is_(None))
        if start:
            zone = setting(tx.conn, tx.lid, "timezone", tx.library["timezone"])
            query = query.where(
                table.c.created_at >= midnight(start, zone),
                table.c.created_at < midnight(end, zone),
            )
        if "待读" in question or "未读" in question:
            query = query.where(table.c.status == "unread")
    else:
        # Only independent, user-entered text. A fixed delivery can duplicate a deleted note.
        table = outcomes
        query = select(
            table.c.id,
            table.c.title,
            table.c.revision,
            table.c.delivered,
            func.left(table.c.content, 1501).label("body"),
        ).where(table.c.kind == "text")
        if start:
            query = query.where(table.c.delivered >= start, table.c.delivered < end)
    query = query.where(table.c.library_id == tx.lid)
    if ident:
        query = query.where(table.c.id == ident)
    else:
        title = func.lower(table.c.title)
        # Prefer an explicitly named area, habit or clipping over a more recent one.
        query = query.order_by(
            func.if_(func.locate(title, question) > 0, func.char_length(title), 0).desc()
        )
        if kind != "occasion":
            order = {
                "clip": clips.c.created_at.desc(),
                "outcome": outcomes.c.delivered.desc(),
                "habit": goals.c.position,
                "area": areas.c.updated_at.desc(),
            }
            query = query.order_by(order[kind]).limit(limit)
    return tx.conn.execute(query.order_by(table.c.id)).mappings().all()


def _matching(tx, kind, question, limit, today=None, start=None, end=None, ident=None):
    if kind == "focus":
        return _focus(tx, start, end)
    rows = _rows(tx, kind, ident, question, limit, start, end)
    if not rows:
        return []
    if not ident:
        named = [r for r in rows if retrieval.norm(r["title"]) in question]
        rows = named or rows
    if kind == "habit":
        return _habits(tx, rows, start, end, today)
    if kind == "occasion":
        from app.modules.occasions.routes import occurrence

        dates = []
        for row in rows:
            day = occurrence(row["target_date"], row["recurrence"], start or today)
            if start and not start <= day < end:
                continue
            repeat = {"once": "一次", "yearly": "每年", "leap_only": "仅闰年"}[row["recurrence"]]
            mode = "正数" if row["mode"] == "since" else "倒数"
            text = (
                f"纪念日：{row['title']}（{mode}，{repeat}）\n"
                f"原始日期：{row['target_date']}，本次日期：{day}"
            )
            item = _item(
                kind,
                row,
                text,
                today=str(today),
                start=str(start) if start else None,
                end=str(end) if end else None,
            )
            dates.append(((day < today, abs((day - today).days)), item))
        return [item for _, item in sorted(dates, key=lambda pair: pair[0])[:limit]]
    result = []
    for row in rows:
        if kind == "area":
            body = row["description"]
            text = f"领域：{row['title']}\n下一步：{row['next_step']}\n说明：{body[:1500]}"
        elif kind == "clip":
            body = row["body"]
            # The default clipping title includes the URL path, which can carry tokens.
            if row["url"]:
                link = urlsplit(row["url"])
                if link.hostname and row["title"] == (link.hostname + link.path)[:512]:
                    row = dict(row, title=link.hostname)
            state = {"reading": "在读", "unread": "未读", "read": "已读"}[row["status"]]
            text = (
                f"剪藏：{row['title']}（{row['media']}，{state}）\n作者：{row['author']}"
                f"\n进度：{row['progress']}\n摘录：{body[:1500]}"
            )
        else:
            body = row["body"]
            text = f"成果：{row['title']}\n交付日期：{row['delivered']}\n内容：{body[:1500]}"
        result.append(_item(kind, row, text, partial=len(body) > 1500))
    return result


def evidence(tx, question, today: date, limit=8) -> list[dict]:
    from .global_context import window

    if limit <= 0:
        return []
    question = retrieval.norm(question)
    groups = []
    review = (
        "领域" not in question
        and "项目" not in question
        and any(
            t in question
            for t in ("最近状态", "最近的状态", "近期状态", "近况", "最近怎么样", "最近表现")
        )
    )
    period = window(question, today)
    for kind, (_, _, terms) in MODULES.items():
        explicit = any(t in question for t in terms)
        if not explicit and not (review and kind in ("habit", "focus")):
            continue
        if not _enabled(tx, kind):
            continue
        start, end = period[1:] if period else (None, None)
        if not period and kind in ("habit", "focus"):
            start, end = today - 6 * DAY, today + DAY
        groups.append(
            _matching(tx, kind, question, limit if explicit else min(limit, 2), today, start, end)
        )
    # Interleave modules so a long reading list cannot crowd out other requested facts.
    return [e for group in zip_longest(*groups) for e in group if e][:limit]


def valid(tx, e) -> bool:
    kind = e.get("source_kind")
    if (
        e.get("state", "active") != "active"
        or kind not in SOURCE_KINDS
        or not e.get("source_id")
        or not _enabled(tx, kind)
    ):
        return False
    meta = e.get("metadata_json") or {}
    try:
        start, end, today = [
            date.fromisoformat(meta[k]) if meta.get(k) else None for k in ("start", "end", "today")
        ]
    except (ValueError, TypeError):
        return False
    if (start or end or kind in ("habit", "focus")) and not (
        start and end and 0 < (end - start).days <= 366
    ):
        return False
    if kind in ("habit", "occasion") and not today:
        return False
    found = _matching(tx, kind, "", 1, today, start, end, e["source_id"])
    return bool(
        found
        and found[0]["source_id"] == e["source_id"]
        and found[0]["content_hash"] == e.get("content_hash")
        and all(found[0][key] == e[key] for key in ("title", "excerpt") if key in e)
    )
