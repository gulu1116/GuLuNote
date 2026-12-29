"""同一快照的日期筛选、计数和签名续页。"""
import base64
from datetime import datetime
import hmac
import json
import re
from unicodedata import unidata_version

from sqlalchemy import and_, func, or_, select, true

from app.core.errors import Problem, require
from app.core.types import canonical, digest
from . import dates
from .links import signed_rows
from .read import AVAILABLE_TASK, CURRENT_TASK
from .schema import task_links, tasks


def revision(conn, lid):
    # Tasks are retained. Every insertion or effective change advances this sum.
    return str(conn.scalar(select(func.sum(tasks.c.revision)).where(tasks.c.library_id == lid)) or 0)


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


def keyword_candidate(text, needle):
    # Unicode 15.0 折叠不删除字符，且下列汉字仅能由自身产生。因此匹配
    # 必含同一连续原文。仅取短片段作必要条件，最终仍以完整 casefold 为准。
    if unidata_version == "15.0.0" and (han := re.search(r"[\u4e00-\u9fff]{1,16}", needle)):
        return func.locate(han.group(), text) > 0
    # LOWER 不能替代 casefold（如 ß→ss），保留所有非 ASCII 候选。
    candidate = func.length(text) != func.char_length(text)
    if needle.isascii():
        return or_(candidate, func.locate(needle, func.lower(text)) > 0)
    return candidate


def filtered_page(conn, ordered, q, window, zone, boundary, limit):
    # 日期和全文折叠在同一有序流中判断。只保留当前页和一条续页记录。
    fields = [tasks.c.id, boundary.label("in_page")]
    if window:
        fields.extend((tasks.c.plan_kind, tasks.c.plan_start, tasks.c.start_date,
                       tasks.c.start_utc, tasks.c.due_date, tasks.c.end_utc))
    scan = ordered
    if q:
        needle = q.casefold()
        text = func.concat(tasks.c.title, " ", tasks.c.description)
        scan = scan.where(keyword_candidate(text, needle))
        fields.append(text.label("content"))
    total, ids = 0, []
    with conn.execute(scan.with_only_columns(*fields).execution_options(yield_per=32)) as stream:
        for task in stream.mappings():
            if window and not window.matches(task, dates.bounds(task, zone)):
                continue
            if q and needle not in task["content"].casefold():
                continue
            total += 1
            if task["in_page"] and len(ids) <= limit:
                ids.append(task["id"])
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
    query = select(tasks).where(tasks.c.library_id == lid)
    if state == "trash":
        query = query.where(tasks.c.promoted_project_id.is_(None), tasks.c.trashed_at.is_not(None))
    elif state == "cancelled":
        query = query.where(CURRENT_TASK, tasks.c.cancelled_at.is_not(None))
    else:
        query = query.where(AVAILABLE_TASK)
    if priority:
        query = query.where(tasks.c.priority == priority)
    if completed is not None:
        query = query.where(tasks.c.completed_at.is_not(None) if completed
                            else tasks.c.completed_at.is_(None))
    window = None
    if view == "none":
        query = query.where(tasks.c.plan_kind == "none", tasks.c.start_date.is_(None),
                            tasks.c.due_date.is_(None), tasks.c.start_utc.is_(None),
                            tasks.c.end_utc.is_(None))
    elif view != "all":
        try:
            window = dates.view_window(view, anchor_date or today, timezone)
        except (Problem, OverflowError):
            # 空列表从未解析过日期。维持先判断状态、再校验日期、最后过滤笔记的顺序。
            if conn.scalar(query.with_only_columns(tasks.c.id).limit(1)) is not None:
                raise
    if note_id:
        query = query.where(tasks.c.id.in_(select(task_links.c.task_id)
                                          .where(task_links.c.note_id == note_id)))
    boundary = after(cursor, key, binding) if cursor else true()
    ordered = query.order_by(tasks.c.updated_at.desc(), tasks.c.id)
    if q or window:
        total, rows = filtered_page(conn, ordered, q, window, timezone, boundary, limit)
    else:
        total = conn.scalar(select(func.count()).select_from(query.subquery()))
        rows = conn.execute(ordered.where(boundary).limit(limit + 1)).mappings().all()
    token = None
    if len(rows) > limit:
        last = rows[limit - 1]
        raw = base64.urlsafe_b64encode(canonical(
            [binding, last["updated_at"].isoformat(), last["id"]]
        ).encode()).decode()
        token = raw + "." + signature(key, raw)
    return {**clock.public(), "items": signed_rows(db, conn, library, rows[:limit]), "total": total,
            "next_cursor": token, "has_more": bool(token), "list_revision": version}
