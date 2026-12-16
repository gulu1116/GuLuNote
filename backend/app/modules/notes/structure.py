"""Field-level recovery uses note events, never a content version."""

from fastapi import Request
from sqlalchemy import select
from app.core.types import Expected, Counter, iso
from types import SimpleNamespace
from app.core.errors import require
from app.infrastructure.edit import check
from app.infrastructure.schema import events
from app.main import response
from app.modules.properties import NOTE_FIELDS
from . import editing, lifecycle, service


class Undo(Expected):
    event_id: str
    field: str
    expected_tree_revision: Counter


FIELDS = {*NOTE_FIELDS, "title", "tag_ids", "folder_id", "is_pinned", "is_favorite", "archived"}


def changes(event):
    delta = event["delta"]
    action = event["action"]
    if action in ("favorite", "pin"):
        field = "is_favorite" if action == "favorite" else "is_pinned"
        if isinstance(delta.get(field), bool):
            return {field: [not delta[field], delta[field]]}
    if action == "archive":
        return {"archived": [not delta["value"], delta["value"]]}
    return {k: pair for k, pair in delta.items()
            if k in FIELDS and isinstance(pair, list) and len(pair) == 2}


def history(conn, library, row):
    later = set()
    expected = int(row["revision"])
    current = {**row, "archived": bool(row["archived_at"])}
    query = select(events).where(
        events.c.library_id == library["id"], events.c.epoch == library["epoch"],
        events.c.entity_type == "note", events.c.entity_id == row["id"],
        events.c.after_revision.is_not(None)
    ).order_by(events.c.after_revision.desc(), events.c.id).limit(100)
    for event in conn.execute(query).mappings():
        if event["after_revision"] != expected:
            break  # No proof of intervening changes.
        action = event["action"]
        if action not in ("metadata", "favorite", "pin", "archive", "restore", "save", "tags"):
            break
        pairs = changes(event)
        for field, (before, after) in pairs.items():
            if action in ("save", "restore"):
                continue
            yield dict(event_id=event["id"], field=field, before=before, after=after,
                       available=field not in later and current[field] == after,
                       source=event["source"], time=iso(event["effective_at"]),
                       batch_id=event["delta"].get("batch_id"), operation_id=event["operation_id"])
        later.update(pairs)
        if action == "tags":
            later.add("tag_ids")
        if action == "restore" or (action == "save" and "title_changed" not in event["delta"]):
            later.add("title")
        if event["delta"].get("title_changed"):
            later.add("title")
        expected = event["before_revision"]


def undo(db, tx, nid, cmd):
    from .routes import Metadata
    row = editing.detail(db, tx.conn, tx.library, nid)
    check(cmd, row, cmd.expected_revision)
    change = next((item for item in history(tx.conn, tx.library, row)
                   if item["event_id"] == cmd.event_id and item["field"] == cmd.field), None)
    require(change and change["available"], "FIELD_CHANGED", "这个字段已被修改，请保留后续变更")
    field, before = cmd.field, change["before"]
    link = {k: change[k] for k in ("event_id","operation_id","batch_id")}
    if field == "archived":
        lifecycle.archive(tx, nid, SimpleNamespace(value=before, expected_revision=cmd.expected_revision), undo_of=link)
    elif field in ("is_favorite", "is_pinned"):
        kind = "favorite" if field == "is_favorite" else "pin"
        service.metadata(tx, nid, SimpleNamespace(value=before, expected_revision=cmd.expected_revision), kind)
        revision = int(row["revision"])
        tx.event("note", nid, "metadata", revision, revision+1,
                 delta={field:[row[field], before], "undo_of":link})
    else:
        values = {}
        if field == "title":
            values["title"] = before
        elif field in NOTE_FIELDS:
            values[field] = before
        elif field == "folder_id":
            from app.modules.catalog.schema import sections
            from app.modules.catalog.service import folder
            target = folder(tx.conn, tx.lid, before)
            section = tx.conn.scalar(select(sections.c.code).where(sections.c.id == target["section_id"]))
            require(not row["is_favorite"] or section != "inbox", "FIELD_CHANGED",
                    "移动会清除收藏，请先处理收藏")
            values.update(target_folder_id=before, expected_tree_revision=cmd.expected_tree_revision)
        else:
            values.update(add_tag_ids=sorted(set(before)-set(row["tag_ids"])),
                          remove_tag_ids=sorted(set(row["tag_ids"])-set(before)))
        # 只允许恢复原事件中记录的未知旧码，外部输入仍须通过白名单。
        patch = Metadata(**cmd.model_dump(exclude={"field","event_id","expected_tree_revision"}))
        patch = patch.model_copy(update=values)
        manual = None
        if field == "folder_id":
            delta = tx.conn.scalar(select(events.c.delta).where(
                events.c.library_id == tx.lid, events.c.id == cmd.event_id))
            manual = delta.get("manual_folder", [row["manual_folder"]])[0]
        return editing.patch(db, tx, nid, patch, undo_of=link, manual=manual)
    return editing.detail(db, tx.conn, tx.library, nid)


def register(app, write):
    db = app.state.db

    @app.get("/api/v1/notes/{id}/structure")
    def listing(id: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            library = db.identity(conn)
            row = editing.detail(db, conn, library, id)
            return response(request, dict(items=list(history(conn, library, row)),
                                         revision=row["revision"], library_epoch=library["epoch"],
                                         tree_revision=row["tree_revision"], library_id=library["id"]))

    @app.post("/api/v1/notes/{id}/structure/undo")
    def apply(id: str, cmd: Undo, request: Request):
        return write(request, cmd, f"POST /notes/{id}/structure/undo",
                     lambda tx: undo(db, tx, id, cmd),
                     lambda tx: service.get(tx.conn, tx.lid, id))
