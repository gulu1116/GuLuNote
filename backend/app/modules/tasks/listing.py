"""同一快照的日期筛选、计数和签名续页。"""
import base64
from datetime import datetime
import hmac
import json
import re
from unicodedata import unidata_version
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select

from app.core.errors import require
from app.core.types import canonical, digest
from app.infrastructure.schema import settings
from .links import signed_rows
from .schema import task_links, tasks
from .service import period


def date_filter(view, anchor):
    if view == "none":
        return tasks.c.plan_kind == "none"
    from datetime import timedelta

    start = {
        "day": anchor,
        "week": anchor - timedelta(days=anchor.weekday()),
        "month": anchor.replace(day=1),
        "year": anchor.replace(month=1, day=1),
    }[view]
    _, end = period(view, start)
    options = [and_(tasks.c.due_date >= start, tasks.c.due_date < end)]
    # 月、年首日可能与上一周期的周计划重叠。
    for kind in ("day", "week", "month", "year"):
        lower = start - timedelta(days=start.weekday()) if kind == "week" else start
        options.append(and_(tasks.c.plan_kind == kind, tasks.c.plan_start >= lower,
                            tasks.c.plan_start < end))
        if kind == view:
            break
    return or_(*options)


def signature(key, raw):
    return hmac.digest(key, b"tasks/v1/" + raw.encode(), "sha256").hex()


def after(cursor, key, binding):
    try:
        raw, sig = cursor.split(".")
        require(hmac.compare_digest(signature(key, raw), sig), "INVALID_CURSOR", "Invalid cursor", 422)
        previous, stamp, id = json.loads(base64.urlsafe_b64decode(raw))
        require(previous == binding, "SEARCH_CHANGED", "Refresh the task list")
        stamp = datetime.fromisoformat(stamp)
    except (ValueError, TypeError):
        require(False, "INVALID_CURSOR", "Invalid cursor", 422)
    return or_(tasks.c.updated_at < stamp, and_(tasks.c.updated_at == stamp, tasks.c.id > id))


def keyword_page(conn, query, q, boundary, limit):
    # Unicode 15.0 折叠不删除字符，且下列汉字仅能由自身产生。因此匹配
    # 必含同一连续原文。仅取短片段作必要条件，最终仍以完整 casefold 为准。
    needle = q.casefold()
    text = func.concat(tasks.c.title, " ", tasks.c.description)
    if unidata_version == "15.0.0" and (han := re.search(r"[\u4e00-\u9fff]{1,16}", needle)):
        candidate = func.locate(han.group(), text) > 0
    else:
        # LOWER 不能替代 casefold（如 ß→ss），保留所有非 ASCII 候选。
        candidate = func.length(text) != func.char_length(text)
        if needle.isascii():
            candidate = or_(candidate, func.locate(needle, func.lower(text)) > 0)
    ordered = query.order_by(tasks.c.updated_at.desc(), tasks.c.id)
    scan = ordered.where(candidate).with_only_columns(tasks.c.id, text, boundary)
    total = 0
    ids = []
    with conn.execute(scan.execution_options(yield_per=32)) as stream:
        for tid, content, in_page in stream:
            if needle in content.casefold():
                total += 1
                if in_page and len(ids) < limit + 1:
                    ids.append(tid)
    rows = conn.execute(ordered.where(tasks.c.id.in_(ids))).mappings().all() if ids else []
    return total, rows


def page(db, conn, view, anchor_date, completed, q, note_id, cursor, limit):
    require(1 <= limit <= 100, "INVALID_INPUT", "Choose a limit between 1 and 100", 422)
    library = db.identity(conn)
    lid = library["id"]
    timezone = conn.scalar(select(settings.c.value_json).where(
        settings.c.library_id == lid, settings.c.key == "timezone"
    )) or library["timezone"]
    today = datetime.now(ZoneInfo(timezone)).date()
    # 02 禁硬删，新增及每次有效修改均递增，旧库无需新增计数列。
    revision = conn.scalar(select(func.sum(tasks.c.revision)).where(tasks.c.library_id == lid)) or 0
    binding = digest([lid, library["epoch"], str(today), timezone, str(revision), view,
                      str(anchor_date), completed, q, note_id])
    key = (db.config.root / "secrets/session.key").read_bytes()
    query = select(tasks).where(tasks.c.library_id == lid)
    if completed is not None:
        query = query.where(tasks.c.completed_at.is_not(None) if completed
                            else tasks.c.completed_at.is_(None))
    if view != "all":
        query = query.where(date_filter(view, anchor_date or today))
    if note_id:
        query = query.where(tasks.c.id.in_(select(task_links.c.task_id)
                                          .where(task_links.c.note_id == note_id)))
    boundary = after(cursor, key, binding) if cursor else True
    if q:
        total, rows = keyword_page(conn, query, q, boundary, limit)
    else:
        total = conn.scalar(select(func.count()).select_from(query.subquery()))
        rows = conn.execute(query.where(boundary).order_by(tasks.c.updated_at.desc(), tasks.c.id)
                           .limit(limit + 1)).mappings().all()
    token = None
    if len(rows) > limit:
        last = rows[limit - 1]
        raw = base64.urlsafe_b64encode(canonical(
            [binding, last["updated_at"].isoformat(), last["id"]]
        ).encode()).decode()
        token = raw + "." + signature(key, raw)
    return {"items": signed_rows(db, conn, library, rows[:limit]), "total": total,
            "next_cursor": token, "has_more": bool(token), "list_revision": str(revision)}
