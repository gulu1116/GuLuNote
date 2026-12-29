"""同一快照的日期筛选、计数和签名续页。"""
import base64
from datetime import datetime
import hmac
import json
import re
from unicodedata import unidata_version


from sqlalchemy import and_, func, or_, select

from app.core.errors import require
from app.core.types import canonical, digest
from . import dates
from .links import signed_rows
from .schema import task_links, tasks


def revision(conn, lid):
    # Tasks are retained. Every insertion or effective change advances this sum.
    return str(conn.scalar(select(func.sum(tasks.c.revision)).where(tasks.c.library_id == lid)) or 0)


def date_filter(conn, query, view, anchor, zone):
    # 按库区逐项判交集，只读时间列，避免全量加载说明正文或依赖 MySQL 时区表。
    if view == "none":
        return and_(tasks.c.plan_kind == "none", tasks.c.start_date.is_(None),
                    tasks.c.due_date.is_(None), tasks.c.start_utc.is_(None), tasks.c.end_utc.is_(None))
    keys = ("id","plan_kind","plan_start","start_date","start_utc","due_date","end_utc")
    projection = query.with_only_columns(*(tasks.c[k] for k in keys))
    with conn.execute(projection.execution_options(yield_per=128)) as stream:
        ids = [r["id"] for r in stream.mappings() if dates.in_view(r, view, anchor, zone)]
    return tasks.c.id.in_(ids)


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


def page(db, conn, view, anchor_date, completed, q, note_id, cursor, limit, state="active", priority=None):
    require(1 <= limit <= 100, "INVALID_INPUT", "Choose a limit between 1 and 100", 422)
    library = db.identity(conn)
    lid = library["id"]
    clock = dates.Clock.read(conn, library)
    today, timezone = clock.today, clock.timezone
    version = revision(conn, lid)
    binding = digest([lid, library["epoch"], str(today), timezone, version, view,
                      str(anchor_date), completed, q, note_id, state, priority])
    key = (db.config.root / "secrets/session.key").read_bytes()
    query = select(tasks).where(tasks.c.library_id == lid, tasks.c.promoted_project_id.is_(None))
    if state == "trash":
        query = query.where(tasks.c.trashed_at.is_not(None))
    else:
        query = query.where(tasks.c.trashed_at.is_(None), tasks.c.cancelled_at.is_not(None)
                            if state == "cancelled" else tasks.c.cancelled_at.is_(None))
    if priority:
        query = query.where(tasks.c.priority == priority)
    if completed is not None:
        query = query.where(tasks.c.completed_at.is_not(None) if completed
                            else tasks.c.completed_at.is_(None))
    if view != "all":
        query = query.where(date_filter(conn, query, view, anchor_date or today, timezone))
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
    return {**clock.public(), "items": signed_rows(db, conn, library, rows[:limit]), "total": total,
            "next_cursor": token, "has_more": bool(token), "list_revision": version}
