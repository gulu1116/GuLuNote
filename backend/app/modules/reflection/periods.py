"""按库日生成周期笔记。只有用户确认时才更新指定的汇总块。"""

from datetime import date, timedelta
import re
from typing import Literal

from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import Write, digest, uid
from app.infrastructure.edit import proof_factory, check
from app.infrastructure.schema import events
from app.modules.captures import diary
from app.modules.captures.schema import period_bindings as bindings, captures
from app.modules.notes import service
from app.modules.notes.commands import NoteDraft
from app.modules.notes.schema import notes
from app.modules.tasks import dates
from app.modules.tasks.schema import tasks

Kind = Literal["week", "month", "quarter", "year"]


class Open(Write):
    action: Literal["open", "blank", "refresh", "insert", "unbind"] = "open"
    expected_revision: str | None = None


def span(kind, day):
    require(1001 <= day.year <= 9998, "INVALID_DATE", "日期超出范围", 422)
    if kind == "week":
        year, week, _ = day.isocalendar()
        return *dates.period(kind, dates.first_day(kind, day)), f"{year}-W{week:02}"
    months = {"month": 1, "quarter": 3, "year": 12}[kind]
    index = (day.month - 1) // months
    start = date(day.year, index * months + 1, 1)
    year, month = divmod(start.month - 1 + months, 12)
    label = {"month": f"{day:%Y-%m}", "quarter": f"{day.year}-Q{index + 1}", "year": str(day.year)}[
        kind
    ]
    return start, date(day.year + year, month + 1, 1), label


def facts(conn, lib, start, end, flags):
    lid = lib["id"]
    completed = select(events.c.entity_id).where(
        events.c.library_id == lid,
        events.c.entity_type == "task",
        events.c.action == "complete",
        events.c.library_day >= start,
        events.c.library_day < end,
    )
    rows = conn.execute(
        select(tasks.c.id, tasks.c.title)
        .where(tasks.c.library_id == lid, tasks.c.trashed_at.is_(None), tasks.c.id.in_(completed))
        .order_by(tasks.c.title, tasks.c.id)
    )
    result = [("完成", i, title) for i, title in rows]
    if flags["capture_enabled"]:
        rows = conn.execute(
            select(captures.c.capture_id, captures.c.day_key)
            .where(
                captures.c.library_id == lid,
                captures.c.trashed_at.is_(None),
                captures.c.day_key >= start,
                captures.c.day_key < end,
            )
            .order_by(captures.c.captured_at, captures.c.capture_id)
        )
        result.extend(("速记", i, str(d)) for i, d in rows)
    if flags["projects_enabled"]:
        from app.modules.resources.schema import outcomes

        rows = conn.execute(
            select(outcomes.c.id, outcomes.c.title)
            .where(
                outcomes.c.library_id == lid,
                outcomes.c.delivered >= start,
                outcomes.c.delivered < end,
            )
            .order_by(outcomes.c.delivered, outcomes.c.id)
        )
        result.extend(("成果", i, title) for i, title in rows)
    last = end - timedelta(days=1)
    if flags["habits_enabled"]:
        from app.modules.routines import habits

        checks = habits.summary(conn, lib, start, last)
        if checks["due"]:
            result.append(("打卡", lid, f'{checks["done"]}/{checks["due"]} · 全勤 {checks["full_days"]} 天'))
    if flags["focus_enabled"]:
        from app.modules.routines import focus

        timer = focus.summary(conn, lib, start, last)
        if timer["starts"] or timer["seconds"]:
            result.append(("专注", lid, f'{timer["seconds"] // 60} 分钟 · 完成 {timer["completed"]} 轮'))
    return result


def block_text(rows):
    # 绝不把标题当成 Markdown 命令、链接或待办执行。
    lines = []
    for kind, _, title in rows:
        title = re.sub(r"([^\w\s])", r"\\\1", " ".join(title.split()))
        lines.append(f"- {kind} · {title}")
    text = "\n".join(lines) or "暂无记录"
    return f"## 周期汇总\n\n{text}\n\n---"


def locate(body, previous_hash):
    # 只覆盖独立、唯一、未经手改的 Markdown 段落，散列不混入可编辑正文。
    if not re.search(r"^## 周期汇总$", body, re.M):
        return "missing", None
    match = re.search(r"^## 周期汇总\n\n.*?\n\n---$", body, re.M | re.S)
    if not match or body.count("## 周期汇总") != 1 or digest(match[0]) != previous_hash:
        return "edited", None
    # The exact first-line ATX heading cannot be inside a fenced block.
    if match.start():
        from app.modules.notes.document_parser import parser

        line = body.count("\n", 0, match.start())
        if not any(t.type == "heading_open" and t.map[0] == line for t in parser.parse(body)):
            return "edited", None
    return "intact", match


def _flags(conn, lib):
    from app.modules import features

    return features.local(
        conn, lib,
        "period_enabled", "capture_enabled", "habits_enabled", "focus_enabled", "projects_enabled",
    )


def _summary(conn, lib, window, flags):
    start, end, label = window
    return dict(
        label=label, start=str(start), end=str(end - timedelta(days=1)),
        items=facts(conn, lib, start, end, flags), state="new", note_id=None,
    )


def _bound(db, conn, lib, kind, b, info, *, head=None):
    """Build the proof and retain its exact note and block for a same-transaction edit."""
    previous = select(events.c.delta).where(
        events.c.library_id == lib["id"], events.c.entity_type == "period",
        events.c.entity_id == b["block_id"], events.c.after_revision == b["revision"],
    ).limit(1).scalar_subquery().label("previous")
    if head is None:
        query = select(notes.c.id, notes.c.revision, notes.c.state, notes.c.title,
                       notes.c.markdown, previous).where(notes.c.library_id == lib["id"])
    else:
        query = service.with_folder_status(select(notes, previous), lib["id"])
    query = query.where(notes.c.id == b["note_id"])
    n = conn.execute(query).mappings().one()
    info.update(note_id=n["id"], state="trashed")
    match = text = None
    if n["state"] == "active":
        status, match = locate(n["markdown"], (n["previous"] or {}).get("summary_hash"))
        if match:
            text = block_text(info["items"])
            if match[0] == text:
                status = "current"
        info.update(state=status, title=n["title"])
    sign = proof_factory(db, conn, lib, head=head)
    info.update(sign("period", n, [kind, info["start"], b["block_id"], info]))
    return n, match, text


def preview(db, conn, lib, kind, day):
    flags = _flags(conn, lib)
    require(flags["period_enabled"], "FEATURE_DISABLED", "周期笔记已停用", 403)
    window = span(kind, day)
    b = diary.binding(conn, lib["id"], window[0], kind)
    info = _summary(conn, lib, window, flags)
    if b:
        _bound(db, conn, lib, kind, b, info)
    return info


def change(db, tx, cmd, kind, day):
    flags = _flags(tx.conn, tx.library)
    require(flags["period_enabled"] is True, "FEATURE_DISABLED", "Enable this feature first", 403)
    require(
        str(tx.head["authorization_version"]) == cmd.authorization_version,
        "AUTHORIZATION_CHANGED",
        "请刷新设置",
        403,
    )
    window = span(kind, day)
    start, end, label = window
    b = diary.binding(tx.conn, tx.lid, start, kind)
    if cmd.action in ("open", "blank"):
        if b:
            query = service.with_folder_status(select(notes.c.id, notes.c.state), tx.lid)
            n = tx.conn.execute(query.where(notes.c.id == b["note_id"])).mappings().one()
            service.require_available(n)
            return dict(note_id=n["id"])
        block = uid()
        text = None if cmd.action == "blank" else block_text(facts(tx.conn, tx.library, start, end, flags))
        body = text + "\n\n## 回顾\n\n\n## 下一步\n" if text else ""
        nid = service.create(tx, NoteDraft(title=label, markdown=body))["id"]
        tx.conn.execute(
            bindings.insert().values(
                library_id=tx.lid,
                kind=kind,
                day_key=start,
                block_id=block,
                note_id=nid,
                revision=1,
            )
        )
        rev = 1
    else:
        require(b, "REVISION_CONFLICT", "绑定已改变")
        info = _summary(tx.conn, tx.library, window, flags)
        n, match, text = _bound(db, tx.conn, tx.library, kind, b, info, head=tx.head)
        check(cmd, info, cmd.expected_revision)
        nid = n["id"]
        key = (bindings.c.library_id == tx.lid) & (bindings.c.note_id == nid)
        block, rev = b["block_id"], b["revision"] + 1
        if cmd.action == "unbind":
            tx.conn.execute(delete(bindings).where(key))
        else:
            service.require_available(n)
            body = n["markdown"]
            if cmd.action == "insert":
                require(info["state"] == "missing", "CHECK_SOURCE", "请先核对汇总位置")
                text = block_text(info["items"])
                body += "\n\n" + text + "\n"
            else:
                require(match, "CHECK_SOURCE", "汇总已删除或改写，请先核对")
                body = body[: match.start()] + text + body[match.end() :]
            if body != n["markdown"]:
                diary.save_body(tx, {c.name: n[c.name] for c in notes.c}, body)
            tx.conn.execute(update(bindings).where(key).values(revision=rev))
    tx.change("period", block, rev)
    tx.event(
        "period",
        block,
        cmd.action,
        rev - 1 or None,
        rev,
        delta=dict(
            note_id=nid,
            kind=kind,
            start=str(start),
            summary_hash=digest(text) if text and cmd.action != "unbind" else None,
        ),
    )
    return dict(note_id=None if cmd.action == "unbind" else nid)
