"""使用既有 Markdown 结构解析器建立可重建的行索引。"""

from collections import Counter, defaultdict
import re

from fastapi import Query, Request
from sqlalchemy import delete, select

from app.core.errors import require
from app.core.types import digest, uid
from app.infrastructure.edit import note_proof
from app.infrastructure.uow import locked_tx
from app.main import response
from app.modules.catalog.schema import closure, folders
from app.modules.notes.document_parser import parser
from app.modules.notes.schema import notes
from app.modules.notes import service as note_service

from . import access, service
from .schema import captures, inline_todos as t

BOX = re.compile(r"^((?:[ \t]*>[ \t]*)*[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)\[([ xX])\](?:[ \t]+|$)(.*)")
TEMPLATES = {"模板", "模板示例", "模板示范", "Templates", "Template"}
TOOLS = {"工具区", "系统工具区", "系统工具", "Tools"}


def parse(markdown):
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    heading = ""
    template_level = 0
    tokens = parser.parse(markdown)
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.map:
            continue
        if i and tokens[i - 1].type == "heading_open":
            level = int(tokens[i - 1].tag[1])
            heading = token.content
            if template_level >= level:
                template_level = 0
            if heading in TEMPLATES:
                template_level = template_level or level
            continue
        if template_level:
            continue
        for offset, fragment in enumerate(token.content.split("\n")):
            if not re.match(r"^\[[ xX]\](?:[ \t]|$)", fragment):
                continue
            pos = token.map[0] + offset
            raw = lines[pos]
            match = BOX.match(raw)
            if not match or not match[1].strip():
                continue
            if offset and (">" not in match[1] or any(
                child.type == "code_inline" for child in token.children or []
            )):
                continue
            text = match[3]
            yield dict(position=pos, heading=heading, excerpt=text,
                       checked=match[2] != " ", line_hash=digest([match[1], heading, text]))


def path_of(conn, lid, fid):
    return "/".join(conn.scalars(select(folders.c.name)
        .join(closure, closure.c.ancestor_id == folders.c.id)
        .where(closure.c.library_id == lid, closure.c.descendant_id == fid)
        .order_by(closure.c.depth.desc())))


def scope(lid, kind, sid):
    return (t.c.library_id == lid) & (t.c.source_type == kind) & (t.c.source_id == sid)


def rows(conn, lid, kind, sid):
    return conn.execute(select(t).where(scope(lid, kind, sid))
                        .order_by(t.c.position)).mappings().all()


def rebuild(tx, kind, sid, revision, body, path, *, trusted_toggle=False):
    before = rows(tx.conn, tx.lid, kind, sid)
    after = list(parse(body))
    counts = Counter(r["line_hash"] for r in after)
    by_state = Counter((r["line_hash"], r["checked"]) for r in after)
    previous = defaultdict(list)
    states = defaultdict(list)
    for r in before:
        previous[r["line_hash"]].append(r)
        states[r["line_hash"], r["checked"]].append(r)
    same_shape = [(r["line_hash"], r["position"]) for r in before] == [
        (r["line_hash"], r["position"]) for r in after]
    unchanged = same_shape and (trusted_toggle or all(
        a["checked"] == b["checked"] for a, b in zip(before, after, strict=True)))
    for i, row in enumerate(after):
        key = row["line_hash"]
        old = None
        pair = key, row["checked"]
        if unchanged:
            old = before[i]
        elif len(previous[key]) == counts[key] == 1:
            old = previous[key][0]
        elif len(states[pair]) == by_state[pair] == 1:
            old = states[pair][0]
        # 文本唯一时保留任务链接；手改勾选或缺少中间版本后不再允许旧转换反写。
        continuous = old and (trusted_toggle or old["checked"] == row["checked"]) and (
            revision <= old["source_revision"] + 1)
        row.update(library_id=tx.lid, source_type=kind, source_id=sid, source_revision=revision,
                   path=path, line_id=old["line_id"] if old else uid(),
                   block_id=old["block_id"] if continuous else uid())
    if before:
        tx.conn.execute(delete(t).where(scope(tx.lid, kind, sid)))
    if after:
        tx.conn.execute(t.insert(), after)
    return after


def saved(tx, n):
    if not access.enabled(tx, "inline_todos"):
        return
    path = path_of(tx.conn, tx.lid, n["folder_id"])
    rebuild(tx, "note", n["id"], n["revision"], n["markdown"], path,
            trusted_toggle=getattr(tx, "checkbox_source", None) == n["id"])


def saved_capture(tx, row):
    if access.enabled(tx, "inline_todos") and access.enabled(tx, "capture"):
        rebuild(tx, "capture", row["capture_id"], row["revision"], row["body"], str(row["day_key"]),
                trusted_toggle=getattr(tx, "checkbox_source", None) == row["capture_id"])


def verified_line(conn, lid, kind, sid, revision, body, cmd):
    if cmd.line_id is None:
        return None
    row = conn.execute(select(t).where(
        scope(lid, kind, sid), t.c.line_id == cmd.line_id, t.c.block_id == cmd.block_id,
        t.c.line_hash == cmd.line_hash, t.c.checked == cmd.checked_before,
        t.c.source_revision == revision,
    )).mappings().first()
    current = next((r for r in parse(body) if row and r["position"] == row["position"]), None)
    require(row and current and current["line_hash"] == row["line_hash"]
            and current["checked"] == row["checked"], "REVISION_CONFLICT",
            "Reopen the source and check the original line")
    return row


def toggle(body, line, checked):
    # 与 Markdown 解析器同用 CR/LF；splitlines 会把 U+2028 等正文字符误作换行。
    lines = re.split(r"(\r\n?|\n)", body)
    pos = line["position"] * 2
    require(pos < len(lines), "REVISION_CONFLICT", "Check the original checkbox")
    raw = lines[pos]
    match = BOX.match(raw)
    require(match and match[3] == line["excerpt"] and (match[2] != " ") == line["checked"],
            "REVISION_CONFLICT", "Check the original checkbox")
    at = match.start(2)
    lines[pos] = raw[:at] + ("x" if checked else " ") + raw[at + 1:]
    return "".join(lines)


def document(db, tx, kind, source, path, *, local):
    if kind == "capture":
        sid, body = source["capture_id"], source["body"]
    else:
        sid, body = source["id"], source["markdown"]
    items = rows(tx.conn, tx.lid, kind, sid)
    if not items or items[0]["source_revision"] != source["revision"]:
        items = rebuild(tx, kind, sid, source["revision"], body, path)
    links = service.targets(tx.conn, tx.lid, kind, sid)
    promoted = {link["line_id"] for link in links if link["target_type"] == "task"}
    shown = [{k: row[k] for k in ("position", "line_hash", "block_id", "line_id", "heading",
                                   "checked", "excerpt")}
             for row in items if local or row["line_id"] not in promoted]
    if not shown and not local:
        return None
    if kind == "capture":
        origin = service.detail(db, tx.conn, tx.library, source)
        title = f"速记 · {source['day_key']}"
    else:
        origin = note_proof(db, tx.conn, tx.library, note_service.public(source))
        origin.update(markdown=body, targets=links, assets=[])
        title = source["title"]
    return dict(source_type=kind, source_id=sid, origin=origin, title=title, path=path,
                items=shown, total=len(shown), pending=sum(not r["checked"] for r in shown))


def groups(db, tx, kind, sid, excluded):
    access.permit(tx, "inline_todos")
    result = []
    if kind in (None, "note"):
        blocked = select(closure.c.descendant_id).join(folders, folders.c.id == closure.c.ancestor_id
            ).where(closure.c.library_id == tx.lid, folders.c.state != "active")
        q = select(notes).where(notes.c.library_id == tx.lid, notes.c.state == "active",
            notes.c.archived_at.is_(None), notes.c.folder_id.not_in(blocked))
        q = q.where(notes.c.id == sid) if sid else q.where(notes.c.markdown.contains("["))
        for n in tx.conn.execute(q).mappings():
            path = path_of(tx.conn, tx.lid, n["folder_id"])
            if any(part in TEMPLATES for part in path.split("/")):
                continue
            if not sid and (any(part in TOOLS for part in path.split("/"))
                            or any(path == prefix or path.startswith(prefix + "/") for prefix in excluded)):
                continue
            item = document(db, tx, "note", n, path, local=bool(sid))
            if item:
                result.append(item)
    if kind in (None, "capture") and access.enabled(tx, "capture"):
        q = select(captures).where(captures.c.library_id == tx.lid, captures.c.trashed_at.is_(None))
        q = q.where(captures.c.capture_id == sid) if sid else q.where(captures.c.body.contains("["))
        for row in tx.conn.execute(q).mappings():
            item = document(db, tx, "capture", row, str(row["day_key"]), local=bool(sid))
            if item:
                result.append(item)
    result.sort(key=lambda r: (not r["pending"], r["path"], r["title"], r["source_id"]))
    return dict(items=result, total=sum(r["total"] for r in result),
                pending=sum(r["pending"] for r in result))


def register(app):
    db = app.state.db

    @app.get("/api/v1/inline-todos")
    def listing(request: Request, source_type: str | None = None, source_id: str | None = None,
                exclude: list[str] = Query(default=[])):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            return response(request, groups(db, tx, source_type, source_id, exclude), tx.epoch)
