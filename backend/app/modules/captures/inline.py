"""使用既有 Markdown 结构解析器建立可重建的行索引。"""

from collections import Counter, defaultdict
from itertools import batched
import re

from fastapi import Query, Request
from sqlalchemy import delete, select

from app.core.errors import require
from app.core.types import uid
from app.infrastructure.uow import locked_library
from app.http import response
from app.modules.catalog.queries import blocked_folders
from app.modules.catalog.service import paths_for
from app.modules.notes.document_parser import BOX, TEMPLATES, checkboxes
from app.modules.notes.schema import notes

from . import access, queries
from .schema import captures, inline_todos as t

TOOLS = {"工具区", "系统工具区", "系统工具", "Tools"}


def paths(conn, lid, ids):
    return {fid: "/".join(f["name"] for f in path)
            for fid, path in paths_for(conn, lid, ids).items()}


def path_of(conn, lid, fid):
    return paths(conn, lid, [fid])[fid]


def scope(lid, kind, sid):
    return (t.c.library_id == lid) & (t.c.source_type == kind) & (t.c.source_id == sid)


def rows(conn, lid, kind, sid):
    return queries.lines(conn, lid, kind, [sid])[sid]


def rebuild(tx, kind, sid, revision, path, before, after, *, trusted_toggle=False):
    counts = Counter(r["line_hash"] for r in after)
    by_state = Counter((r["line_hash"], r["checked"]) for r in after)
    previous = defaultdict(list)
    states = defaultdict(list)
    for r in before:
        previous[r["line_hash"]].append(r)
        states[r["line_hash"], r["checked"]].append(r)
    same_shape = [(r["line_hash"], r["position"]) for r in before] == [
        (r["line_hash"], r["position"]) for r in after]
    for i, row in enumerate(after):
        key = row["line_hash"]
        old = None
        pair = key, row["checked"]
        unique = len(previous[key]) == counts[key] == 1
        if same_shape:
            old = before[i]
        elif unique:
            old = previous[key][0]
        elif len(states[pair]) == by_state[pair] == 1:
            old = states[pair][0]
        # 同文行的位置或勾选状态只用于保留可读链接，不能证明旧撤销仍可反写。
        continuous = old and revision == old["source_revision"] + 1 and (
            (trusted_toggle and same_shape) or (unique and old["checked"] == row["checked"]))
        row.update(library_id=tx.lid, source_type=kind, source_id=sid, source_revision=revision,
                   path=path, line_id=old["line_id"] if old else uid(),
                   block_id=old["block_id"] if continuous else uid())
    if before:
        tx.conn.execute(delete(t).where(scope(tx.lid, kind, sid)))
    if after:
        tx.conn.execute(t.insert(), after)
    return after


def saved(tx, n, document):
    sid = n["id"]
    prepared = getattr(tx, "imported_notes", {}).get(sid)
    if not (access.enabled(tx, "inline_todos") if prepared is None else prepared):
        return
    path = path_of(tx.conn, tx.lid, n["folder_id"]) if document.todos else ""
    before = [] if prepared else rows(tx.conn, tx.lid, "note", sid)
    rebuild(tx, "note", sid, n["revision"], path, before,
            document.todos, trusted_toggle=getattr(tx, "checkbox_source", None) == sid)


def saved_capture(tx, row):
    if access.enabled(tx, "inline_todos", "capture"):
        sid = row["capture_id"]
        rebuild(tx, "capture", sid, row["revision"], str(row["day_key"]),
                rows(tx.conn, tx.lid, "capture", sid), list(checkboxes(row["body"])),
                trusted_toggle=getattr(tx, "checkbox_source", None) == sid)


def verified_line(conn, lid, kind, sid, revision, body, cmd):
    if cmd.line_id is None:
        return None
    row = conn.execute(select(t).where(
        scope(lid, kind, sid), t.c.line_id == cmd.line_id, t.c.block_id == cmd.block_id,
        t.c.line_hash == cmd.line_hash, t.c.checked == cmd.checked_before,
    )).mappings().first()

    def locate(position):
        return next((r for r in checkboxes(body) if r["position"] == position), None)

    return verify_line(row, revision, locate)


def verify_line(row, revision, locate):
    current = row and row["source_revision"] == revision and locate(row["position"])
    require(current and current["line_hash"] == row["line_hash"]
            and current["excerpt"] == row["excerpt"] and current["checked"] == row["checked"],
            "REVISION_CONFLICT",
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


def indexed_lines(tx, kind, sources):
    key, text = ("capture_id", "body") if kind == "capture" else ("id", "markdown")
    ids = [row[key] for row, _ in sources]
    indexed = queries.lines(tx.conn, tx.lid, kind, ids)
    links = queries.targets(tx.conn, tx.lid, kind, ids)
    for source, path in sources:
        sid = source[key]
        items = indexed[sid]
        if not items or items[0]["source_revision"] != source["revision"]:
            indexed[sid] = rebuild(tx, kind, sid, source["revision"], path, items, list(checkboxes(source[text])))
    return indexed, links


def documents(tx, kind, sources, *, local):
    if not sources:
        return []
    capture = kind == "capture"
    indexed, links = indexed_lines(tx, kind, sources)
    selected, result = [], []
    for source, path in sources:
        sid = source["capture_id" if capture else "id"]
        items = indexed[sid]
        promoted = {link["line_id"] for link in links[sid] if link["target_type"] == "task"}
        shown = [{k: row[k] for k in ("position", "line_hash", "block_id", "line_id", "heading",
                                       "checked", "excerpt")}
                 for row in items if local or row["line_id"] not in promoted]
        if shown or local:
            selected.append(source)
            title = f"速记 · {source['day_key']}" if capture else source["title"]
            result.append(dict(source_type=kind, source_id=sid, origin=None, title=title, path=path,
                               items=shown, total=len(shown), pending=sum(not r["checked"] for r in shown)))
    origins = (queries.details(tx, selected, relationships=links) if capture
               else queries.note_origins(tx, selected, links))
    for item, origin in zip(result, origins, strict=True):
        item["origin"] = origin
    return result


def groups(tx, kind, sid, excluded):
    access.permit(tx, "inline_todos")
    result = []
    if kind in (None, "note"):
        blocked = blocked_folders(tx.lid)
        q = select(notes).where(notes.c.library_id == tx.lid, notes.c.state == "active",
            notes.c.archived_at.is_(None), notes.c.folder_id.not_in(blocked))
        q = q.where(notes.c.id == sid) if sid else q.where(notes.c.markdown.contains("["))
        for batch in batched(tx.conn.execute(q).mappings(), 512):
            folders = paths(tx.conn, tx.lid, (n["folder_id"] for n in batch))
            sources = []
            for n in batch:
                path = folders[n["folder_id"]]
                parts = path.split("/")
                if TEMPLATES.intersection(parts):
                    continue
                if not sid and (TOOLS.intersection(parts) or any(
                    path == prefix or path.startswith(prefix + "/") for prefix in excluded
                )):
                    continue
                sources.append((n, path))
            result.extend(documents(tx, "note", sources, local=bool(sid)))
    if kind in (None, "capture") and access.enabled(tx, "capture"):
        q = access.with_entries(tx.lid).where(captures.c.trashed_at.is_(None))
        q = q.where(captures.c.capture_id == sid) if sid else q.where(captures.c.body.contains("["))
        for batch in batched(tx.conn.execute(q).mappings(), 512):
            sources = [(r, str(r["day_key"])) for r in batch]
            result.extend(documents(tx, "capture", sources, local=bool(sid)))
    result.sort(key=lambda r: (not r["pending"], r["path"], r["title"], r["source_id"]))
    return dict(items=result, total=sum(r["total"] for r in result),
                pending=sum(r["pending"] for r in result))


def register(app):
    db = app.state.db

    @app.get("/api/v1/inline-todos")
    def listing(request: Request, source_type: str | None = None, source_id: str | None = None,
                exclude: list[str] = Query(default=[])):
        with locked_library(db) as tx:
            return response(request, groups(tx, source_type, source_id, exclude), tx.epoch)
