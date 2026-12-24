"""按库日生成周期笔记。只有用户确认时才更新指定的汇总块。"""

from datetime import date, timedelta
import re
from typing import Literal

from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import digest, uid
from app.infrastructure.edit import proof, check
from app.infrastructure.schema import events
from app.modules.captures import access, diary
from app.modules.captures.models import Write
from app.modules.captures.schema import period_bindings as bindings, captures
from app.modules.notes import service
from app.modules.notes.routes import New
from app.modules.notes.schema import notes
from app.modules.tasks.schema import tasks

Kind = Literal["week", "month", "quarter", "year"]


class Open(Write):
    action: Literal["open", "blank", "refresh", "insert", "unbind"] = "open"
    expected_revision: str | None = None


def span(kind, day):
    require(1001 <= day.year <= 9998, "INVALID_DATE", "日期超出范围", 422)
    if kind == "week":
        start = day - timedelta(days=day.weekday())
        year, week, _ = day.isocalendar()
        return start, start + timedelta(days=7), f"{year}-W{week:02}"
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
    if flags["capture_enabled"]["value"]:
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
    if flags.get("projects_enabled", {}).get("value"):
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
    if flags["habits_enabled"]["value"]:
        from app.modules.routines import habits

        checks = habits.summary(conn, lib, start, last)
        if checks["due"]:
            result.append(("打卡", lid, f'{checks["done"]}/{checks["due"]} · 全勤 {checks["full_days"]} 天'))
    if flags["focus_enabled"]["value"]:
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
    from app.modules.notes.document_parser import parser

    if not re.search(r"^## 周期汇总$", body, re.M):
        return "missing", None
    match = re.search(r"^## 周期汇总\n\n.*?\n\n---$", body, re.M | re.S)
    if not match or body.count("## 周期汇总") != 1 or digest(match[0]) != previous_hash:
        return "edited", None
    line = body.count("\n", 0, match.start())
    if not any(t.type == "heading_open" and t.map[0] == line for t in parser.parse(body)):
        return "edited", None
    return "intact", match


def managed_block(conn, b, body):
    previous = conn.scalar(
        select(events.c.delta).where(
            events.c.library_id == b["library_id"],
            events.c.entity_type == "period",
            events.c.entity_id == b["block_id"],
            events.c.after_revision == b["revision"],
        )
    )
    return locate(body, (previous or {}).get("summary_hash"))


def preview(db, conn, lib, kind, day):
    from app.modules import features

    flags = features.read(conn, lib)[0]
    require(flags["period_enabled"]["value"], "FEATURE_DISABLED", "周期笔记已停用", 403)
    start, end, label = span(kind, day)
    lid = lib["id"]
    b = (
        conn.execute(
            select(bindings).where(
                bindings.c.library_id == lid, bindings.c.kind == kind, bindings.c.day_key == start
            )
        )
        .mappings()
        .first()
    )
    rows = facts(conn, lib, start, end, flags)
    info = dict(
        label=label,
        start=str(start),
        end=str(end - timedelta(days=1)),
        items=rows,
        state="new",
        note_id=None,
    )
    if not b:
        return info
    n = (
        conn.execute(select(notes).where(notes.c.library_id == lid, notes.c.id == b["note_id"]))
        .mappings()
        .one()
    )
    info.update(note_id=n["id"], state="trashed")
    if n["state"] == "active":
        status, match = managed_block(conn, b, n["markdown"])
        if match and match[0] == block_text(rows):
            status = "current"
        info.update(state=status, title=n["title"])
    info.update(proof(db, conn, lib, "period", n, [kind, str(start), b["block_id"], info]))
    return info


def change(db, tx, cmd, kind, day):
    access.permit(tx, "period")
    require(
        str(tx.head["authorization_version"]) == cmd.authorization_version,
        "AUTHORIZATION_CHANGED",
        "请刷新设置",
        403,
    )
    start, _, label = span(kind, day)
    info = preview(db, tx.conn, tx.library, kind, day)
    nid = info["note_id"]
    if cmd.action in ("open", "blank"):
        if nid:
            service.get(tx.conn, tx.lid, nid)
            return dict(note_id=nid)
        block = uid()
        body = (
            ""
            if cmd.action == "blank"
            else (block_text(info["items"]) + "\n\n## 回顾\n\n\n## 下一步\n")
        )
        nid = service.create(
            tx,
            New(
                library_epoch=tx.epoch,
                operation_id=tx.operation_id,
                title=label,
                markdown=body,
            ),
        )["id"]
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
        require(nid, "REVISION_CONFLICT", "绑定已改变")
        check(cmd, info, cmd.expected_revision)
        key = (bindings.c.library_id == tx.lid) & (bindings.c.note_id == nid)
        b = tx.conn.execute(select(bindings).where(key)).mappings().one()
        block, rev = b["block_id"], b["revision"] + 1
        if cmd.action == "unbind":
            tx.conn.execute(delete(bindings).where(key))
        else:
            n = service.get(tx.conn, tx.lid, nid)
            body = n["markdown"]
            state, match = managed_block(tx.conn, b, body)
            text = block_text(info["items"])
            if cmd.action == "insert":
                require(state == "missing", "CHECK_SOURCE", "请先核对汇总位置")
                body += "\n\n" + text + "\n"
            else:
                require(match, "CHECK_SOURCE", "汇总已删除或改写，请先核对")
                body = body[: match.start()] + text + body[match.end() :]
            if body != n["markdown"]:
                diary.save_body(tx, n, body)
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
            summary_hash=digest(block_text(info["items"]))
            if cmd.action not in ("blank", "unbind")
            else None,
        ),
    )
    return dict(note_id=None if cmd.action == "unbind" else nid)
