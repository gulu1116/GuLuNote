"""Opt-in global answers about named modules, without following links to other objects."""

from collections import defaultdict
from datetime import date
from functools import lru_cache
from heapq import nsmallest
from itertools import zip_longest
from operator import itemgetter
from urllib.parse import urlsplit

from sqlalchemy import bindparam, func, select

from app.core.types import digest
from app.modules import features
from app.modules.occasions.schema import occasions
from app.modules.projects.schema import areas
from app.modules.resources.schema import clips, outcomes
from app.modules.routines import focus, habits
from app.modules.routines.schema import habit_checks, habits as goals
from app.modules.tasks.dates import Clock, midnight
from . import materials, retrieval
from .periods import DAY, window

MODULES = {
    "occasion": ("occasions_enabled", "纪念日", ("纪念日", "倒数日", "倒计时", "生日", "周年")),
    "habit": ("habits_enabled", "习惯打卡", ("习惯", "打卡", "坚持了")),
    "focus": ("focus_enabled", "专注", ("专注", "番茄钟", "番茄时间")),
    "clip": ("clips_enabled", "剪藏", ("剪藏", "稍后读", "待读", "阅读进度", "未读文章")),
    "outcome": (None, "成果", ("交付物", "成果", "已交付")),
    "area": ("projects_enabled", "领域", ("领域", "项目分区")),
}
SOURCE_KINDS = set(MODULES)


def _enabled(tx, kinds, *keys):
    flags = {kind: MODULES[kind][0] for kind in kinds}
    values = features.local(tx.conn, tx.library, *keys, *(k for k in flags.values() if k))
    return values, {kind for kind, key in flags.items() if not key or values[key]}


def _item(kind, row, text, **meta):
    meta.setdefault("partial", False)
    value = digest([kind, row["id"], str(row["revision"]), row["title"], text, meta])
    return materials.object_source(row, kind, MODULES[kind][1], text, meta, value)


def _focus(tx, start, end, zone):
    # Use the report's exact midnight splits and pauses. Never expose linked target snapshots.
    data = focus.summary(tx.conn, dict(id=tx.lid, timezone=zone), start, end - DAY, totals_only=True)
    latest = data["latest"]
    if not latest:
        return []
    title = f"专注记录 · {start}" + (f" 至 {end - DAY}" if end - start > DAY else "")
    minutes, seconds = divmod(data["seconds"], 60)
    text = (
        f"{title}（{zone}）\n有效专注 {minutes} 分 {seconds} 秒，"
        f"完成 {data['completed']} 轮，提前终止 {data['stopped']} 轮。"
    )
    return [_item("focus", dict(latest, title=title), text, start=str(start), end=str(end))]


def _habits(tx, rows, start, end, today):
    checked = habits.records(
        tx.conn, tx.lid, habit_checks.c.habit_id.in_([r["id"] for r in rows]),
        habit_checks.c.day >= start, habit_checks.c.day < end,
    )
    last = end - DAY
    period = dict(start=str(start), end=str(end), today=str(today))
    result = []
    for row in rows:
        dates = checked.get(row["id"], ())
        hits = []
        total = due = 0
        for total, day in enumerate(habits.planned_days(row, start, last), 1):
            if day <= today:
                due = total
            if day in dates:
                hits.append(day)
        state = "暂停中" if row["status"] == "paused" else "启用"
        text = (
            f"习惯：{row['title']}（{state}）\n{start} 至 {last} 计划 {total} 天，"
            f"截至 {today} 应打卡 {due} 天，已打卡 {len(hits)} 天。"
        )
        if hits:
            text += "\n最近打卡日期：" + "、".join(map(str, hits[-31:]))
        result.append(_item("habit", row, text, **period, partial=len(hits) > 31))
    return result


@lru_cache(maxsize=16)
def _query(kind, lookup, dated, unread):
    """Only the statement shape is shared. Bind the library and all user data at execution."""
    first, last = bindparam("first"), bindparam("last")
    if kind == "occasion":
        c = occasions.c
        query = select(c.id, c.revision, c.title, c.target_date, c.mode, c.recurrence).where(
            c.state == "active"
        )
        order = None
    elif kind == "habit":
        c = goals.c
        query = habits.schedules(first, last, c.title, c.revision, c.status).where(c.status != "archived")
        order = c.position
    elif kind == "area":
        c = areas.c
        query = select(
            c.id, c.title, c.revision, c.next_step, func.left(c.description, 1501).label("description"),
        ).where(c.status == "Doing")
        order = c.updated_at.desc()
    elif kind == "clip":
        c = clips.c
        query = select(
            c.id, c.title, c.revision, c.url, c.media, c.author, c.progress, c.status,
            func.left(c.excerpt, 1501).label("body"),
        ).where(c.archived.is_(False), c.note_id.is_(None), c.asset_id.is_(None))
        if dated:
            query = query.where(c.created_at >= first, c.created_at < last)
        if unread:
            query = query.where(c.status == "unread")
        order = c.created_at.desc()
    else:
        # Only independent, user-entered text. A fixed delivery can duplicate a deleted note.
        c = outcomes.c
        query = select(
            c.id, c.title, c.revision, c.delivered, func.left(c.content, 1501).label("body"),
        ).where(c.kind == "text")
        if dated:
            query = query.where(c.delivered >= first, c.delivered < last)
        order = c.delivered.desc()
    query = query.where(c.library_id == bindparam("lid"))
    if lookup:
        query = query.where(c.id.in_(bindparam("ids", expanding=True)))
    else:
        title = func.lower(c.title)
        # Prefer explicit names. Occasions need the complete set for recurrence ranking.
        named = func.locate(title, bindparam("question")) > 0
        query = query.order_by(func.if_(named, func.char_length(title), 0).desc())
        if order is not None:
            query = query.order_by(order).limit(bindparam("take"))
    return query.order_by(c.id)


def _matching(tx, kind, question, limit, today, start, end, ids=None, *, zone=None):
    if zone is None and (kind == "focus" or (kind == "clip" and start)):
        zone = features.setting(tx.conn, tx.library, "timezone")
    if kind == "focus":
        return _focus(tx, start, end, zone)
    dated = bool(start and kind in ("clip", "outcome"))
    unread = kind == "clip" and ("待读" in question or "未读" in question)
    query = _query(kind, bool(ids), dated, unread)
    args = dict(ids=list(ids)) if ids else dict(question=question, take=limit)
    args["lid"] = tx.lid
    if kind == "habit":
        args.update(first=start, last=end - DAY)
    elif dated and kind == "clip":
        args.update(first=midnight(start, zone), last=midnight(end, zone))
    elif dated:
        args.update(first=start, last=end)
    if kind == "occasion":
        with tx.conn.execute(query.execution_options(yield_per=64), args) as rows:
            return _nearest(rows.mappings(), None if ids else question, limit, today, start, end)
    if ids and kind in ("area", "clip", "outcome"):
        return _read_text(tx, query, kind, args)
    rows = tx.conn.execute(query, args).mappings().all()
    if not rows:
        return []
    if not ids:
        named = [r for r in rows if retrieval.norm(r["title"]) in question]
        rows = named or rows
    if kind == "habit":
        return _habits(tx, rows, start, end, today)
    return [_text(kind, row) for row in rows]


def _nearest(rows, question, limit, today, start, end):
    from app.modules.occasions.dates import occurrence

    repeats = {"once": "一次", "yearly": "每年", "leap_only": "仅闰年"}
    named = False

    def ranked():
        nonlocal named
        error = None
        for row in rows:
            match = question is None or retrieval.norm(row["title"]) in question
            if match:
                # Even an out-of-range name excludes the fallback list.
                named = True
            elif named or error:
                continue
            try:
                day = occurrence(row["target_date"], row["recurrence"], start or today)
                if start and not start <= day < end:
                    continue
                repeat = repeats[row["recurrence"]]
            except (KeyError, TypeError, ValueError) as exc:
                # Previously, an unreadable fallback row mattered only without a named match.
                if match:
                    raise
                error = exc
                continue
            yield (not match, day < today, abs((day - today).days)), day, row, repeat
        if error and not named:
            raise error

    result = []
    for rank, day, row, repeat in nsmallest(limit, ranked(), key=itemgetter(0)):
        if named and rank[0]:
            break
        mode = "正数" if row["mode"] == "since" else "倒数"
        text = (
            f"纪念日：{row['title']}（{mode}，{repeat}）\n"
            f"原始日期：{row['target_date']}，本次日期：{day}"
        )
        result.append(_item("occasion", row, text, today=str(today),
                            start=str(start) if start else None, end=str(end) if end else None))
    return result


def _read_text(tx, query, kind, args):
    with tx.conn.execute(query.execution_options(yield_per=1), args) as rows:
        for row in rows.mappings():
            yield _text(kind, row)


def _text(kind, row):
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
    return _item(kind, row, text, partial=len(body) > 1500)


def read_context(tx, question, limit):
    """Resolve the normalized question against one calendar and the requested local flags."""
    review = (
        "领域" not in question
        and "项目" not in question
        and any(
            t in question
            for t in ("最近状态", "最近的状态", "近期状态", "近况", "最近怎么样", "最近表现")
        )
    )
    limits = {}
    for kind, (_, _, terms) in MODULES.items():
        if any(t in question for t in terms):
            limits[kind] = limit
        elif review and kind in ("habit", "focus"):
            limits[kind] = min(limit, 2)
    settings, enabled = _enabled(tx, limits, "timezone", "projects_enabled")
    clock = Clock(settings["timezone"])
    today = clock.today
    period = window(question, today)
    groups = []
    for kind, cap in limits.items():
        if kind not in enabled:
            continue
        start, end = period[1:] if period else (None, None)
        if not period and kind in ("habit", "focus"):
            start, end = today - 6 * DAY, today + DAY
        groups.append(_matching(tx, kind, question, cap, today, start, end, zone=clock.timezone))
    # Interleave modules so a long reading list cannot crowd out other requested facts.
    evidence = [e for group in zip_longest(*groups) for e in group if e][:limit]
    return clock, period, settings["projects_enabled"], evidence


def _period(kind, e):
    if kind not in SOURCE_KINDS or e.get("state", "active") != "active":
        return None
    meta = e.get("metadata_json") or {}
    try:
        start, end, today = [
            date.fromisoformat(meta[k]) if meta.get(k) else None for k in ("start", "end", "today")
        ]
    except (ValueError, TypeError):
        return None
    if (start or end or kind in ("habit", "focus")) and not (
        start and end and 0 < (end - start).days <= 366
    ):
        return None
    if kind in ("habit", "occasion") and not today:
        return None
    return kind, today, start, end


def validator(tx, evidence, *, card=False):
    """Share current originals in this snapshot. Verify every stored excerpt separately."""
    kind_key, source_key = ("kind", "id") if card else ("source_kind", "source_id")
    groups = defaultdict(dict)
    for e in evidence:
        if e.get(source_key) and (key := _period(e.get(kind_key), e)):
            groups[key].setdefault(e[source_key], e)
    _, enabled = _enabled(tx, {key[0] for key in groups})
    rows = {}

    def valid(e):
        key = _period(e.get(kind_key), e)
        if key not in groups or key[0] not in enabled or e.get(source_key) not in groups[key]:
            return False
        kind, today, start, end = key
        # A running focus interval can change even without a database write.
        if key not in rows or kind == "focus":
            ids = groups[key]
            found = _matching(tx, kind, "", len(ids), today, start, end, ids)
            rows[key] = {}
            for item in found:
                ident = item["source_id"]
                if ident in ids:
                    # Reuse identical stored text, retaining the originals only where they differ.
                    stored = ids[ident]
                    rows[key][ident] = {k: stored[k] if stored.get(k) == item[k] else item[k]
                                        for k in ("content_hash", "title", "excerpt")}
        current = rows[key].get(e[source_key])
        return (current is not None and current["content_hash"] == e.get("content_hash")
                and all(current[k] == e[k] for k in ("title", "excerpt") if k in e))

    return valid
