"""笔记只保留可移动的引用标记。读日记和导出时以捕捉 ID 投影原文。"""

from datetime import UTC
from zoneinfo import ZoneInfo
import re

from sqlalchemy import delete, select, update
from app.core.errors import Problem, require
from app.core.types import uid
from app.modules.notes import service as notes
from app.modules.notes.routes import New, Save
from .schema import captures as c, capture_entries as e, period_bindings as p


def binding(conn, lid, day):
    return conn.execute(select(p).where(
        p.c.library_id == lid, p.c.kind == "day", p.c.day_key == day,
    )).mappings().first()


def entry(conn, lid, cid):
    return conn.execute(select(e).where(
        e.c.library_id == lid, e.c.capture_id == cid,
    )).mappings().first()


def marker(block, kind="capture"):
    return f"#{kind}-{block}"


def located(body, block, kind="capture"):
    # 仅整行链接作为位置依据，重复或移入代码块均要求核对。
    from app.modules.notes.document_parser import parser

    url = marker(block, kind)
    if body.count(url) != 1:
        return False
    return any(
        child.type == "link_open" and child.attrGet("href") == url
        for token in parser.parse(body)
        for child in (token.children or [])
    )


def projection(conn, lid, row):
    bound = binding(conn, lid, row["day_key"])
    item = entry(conn, lid, row["capture_id"])
    info = dict(projection_state="pending", note_id=None, block_id=None, note_revision=None)
    if not bound:
        return info
    try:
        note = notes.get(conn, lid, bound["note_id"])
    except Problem:
        return {**info, "projection_state": "trashed"}
    info.update(note_id=note["id"], note_revision=str(note["revision"]))
    if not located(note["markdown"], bound["block_id"], "day"):
        return {**info, "projection_state": "missing_block"}
    if item:
        info["block_id"] = item["block_id"]
        valid = item["note_id"] == note["id"] and located(note["markdown"], item["block_id"])
        info["projection_state"] = "attached" if valid else "missing_entry"
    return info


def save_body(tx, note, body):
    """仅供已在同一库头锁内校验的受管差量与转化命令调用。"""
    return notes.save(tx, note["id"], Save(
        library_epoch=tx.epoch, library_id=tx.lid, operation_id=tx.operation_id,
        writer_id=tx.operation_id, client_seq=str(note["revision"] + 1),
        base_revision=str(note["revision"]), base_content_hash=note["content_hash"],
        title=note["title"], markdown=body, save_kind="auto",
    ))


def heading(block):
    return f"## [快速捕捉]({marker(block, 'day')})"


def open_day(tx, day, *, replace=False):
    bound = binding(tx.conn, tx.lid, day)
    if bound:
        if replace:
            from app.modules.notes.schema import notes as table

            old = tx.conn.scalar(select(table.c.state).where(
                table.c.id == bound["note_id"], table.c.library_id == tx.lid))
            require(old == "trashed", "REVISION_CONFLICT", "Recheck the original diary")
            tx.conn.execute(delete(e).where(e.c.library_id == tx.lid, e.c.note_id == bound["note_id"]))
            tx.conn.execute(delete(p).where(p.c.library_id == tx.lid, p.c.note_id == bound["note_id"]))
        else:
            notes.get(tx.conn, tx.lid, bound["note_id"])
            return bound
    block = uid()
    result = notes.create(tx, New(
        operation_id=tx.operation_id, library_epoch=tx.epoch, library_id=tx.lid,
        title=day.isoformat(), markdown=heading(block) + "\n",
    ))
    values = dict(library_id=tx.lid, kind="day", day_key=day, note_id=result["id"],
                  block_id=block, revision=1)
    tx.conn.execute(p.insert().values(**values))
    tx.event("period", block, "bind", None, 1, delta={"note_id": result["id"], "day": str(day)})
    tx.change("period", block, 1)
    return values


def remove_link(tx, row, *, broken_only=False):
    key = (e.c.library_id == tx.lid) & (e.c.capture_id == row["capture_id"])
    item = entry(tx.conn, tx.lid, row["capture_id"])
    if not item:
        return
    info = projection(tx.conn, tx.lid, row)
    if broken_only:
        require(info["projection_state"] != "attached", "REVISION_CONFLICT", "Entry is still valid")
    else:
        require(info["projection_state"] == "attached", "CHECK_SOURCE", "Check the original entry")
        note = notes.get(tx.conn, tx.lid, item["note_id"])
        lines = note["markdown"].splitlines(keepends=True)
        anchor = marker(item["block_id"])
        for i, line in enumerate(lines):
            if anchor in line:
                require(re.fullmatch(r"\[速记\]\(" + re.escape(anchor) + r"\)", line.strip()),
                        "CHECK_SOURCE", "Check the original entry")
                del lines[i]
                break
        save_body(tx, note, "".join(lines))
    tx.conn.execute(delete(e).where(key))


def attach(tx, row, repair=None):
    info = projection(tx.conn, tx.lid, row)
    if info["projection_state"] == "attached":
        return
    bound = open_day(tx, row["day_key"], replace=repair == "replace")
    note = notes.get(tx.conn, tx.lid, bound["note_id"])
    body = note["markdown"]
    block = bound["block_id"]
    if not located(body, block, "day"):
        require(repair == "repair" and marker(block, "day") not in body,
                "CHECK_SOURCE", "Check the capture section")
        body += "\n\n" + heading(block) + "\n"
    item = entry(tx.conn, tx.lid, row["capture_id"])
    if not item or not located(body, item["block_id"]):
        if item:
            require(repair == "repair" and marker(item["block_id"]) not in body,
                    "CHECK_SOURCE", "Check the original entry")
            block_id = item["block_id"]
        else:
            block_id = uid()
            tx.conn.execute(e.insert().values(
                library_id=tx.lid, capture_id=row["capture_id"], note_id=note["id"],
                block_id=block_id, revision=1))
        # 锚点只包含标识，按时刻和 ID 在读时排序。
        body += f"\n[速记]({marker(block_id)})\n"
    save_body(tx, note, body)
    tx.conn.execute(update(p).where(p.c.library_id == tx.lid, p.c.block_id == block)
                    .values(revision=bound["revision"] + 1))
    tx.change("period", block, bound["revision"] + 1)
    tx.event("period", block, "attach", bound["revision"], bound["revision"] + 1,
             delta={"capture_id": row["capture_id"]})


def entries(conn, lid, note_id):
    return conn.execute(select(c, e.c.block_id).join(
        e, (c.c.capture_id == e.c.capture_id) & (c.c.library_id == e.c.library_id)
    ).where(c.c.library_id == lid, e.c.note_id == note_id, c.c.trashed_at.is_(None))
      .order_by(c.c.captured_at, c.c.capture_id)).mappings().all()


def export_markdown(conn, lid, note_id, markdown):
    if "[速记](#capture-" not in markdown:
        return markdown
    result = markdown
    for row in entries(conn, lid, note_id):
        key = marker(row["block_id"])
        if not located(markdown, row["block_id"]):
            continue
        stamp = row["captured_at"].replace(tzinfo=UTC).astimezone(ZoneInfo(row["timezone"]))
        link = f"[{stamp:%H:%M}](#capture-source-{row['capture_id']})"
        result = result.replace(f"[速记]({key})", link + " " + row["body"])
    return result


def import_markdown(conn, lid, markdown):
    # 交换包中的来源只能识别为同库有效原件的只读链接，不能认领日键或写回。
    from .access import readable

    def identify(match):
        time, cid = match.groups()
        return f"[{time}](#capture-source-{cid})" if readable(conn, lid, cid) else time

    return re.sub(r"\[(\d\d:\d\d)\]\(#capture-source-([0-9a-f-]{36})\)", identify, markdown)
