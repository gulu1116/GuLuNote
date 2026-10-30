"""Reversible visibility changes; attachments and content remain intact."""

from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import now
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, closure
from .schema import notes
from . import service


def archive(tx, id, cmd):
    require(not cmd.value, "UPGRADE_REQUIRED", "归档已改为归类到目录，请刷新页面后使用 AI 归类", 409)
    note = service.get(tx.conn, tx.lid, id)
    require(
        note["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "笔记已变化，请刷新"
    )
    require(bool(note["archived_at"]) != cmd.value, "NO_CHANGES", "归档状态未变化", 422)
    tx.conn.execute(
        update(notes)
        .where(notes.c.id == id)
        .values(archived_at=now() if cmd.value else None, revision=note["revision"] + 1)
    )
    tx.head["search_revision"] += 1
    tx.change("note", id, note["revision"] + 1)
    return {"id": id, "revision": str(note["revision"] + 1)}


def trash(tx, id, kind, cmd):
    root = (
        catalog.folder(tx.conn, tx.lid, id)
        if kind == "folder"
        else service.get(tx.conn, tx.lid, id)
    )
    require(
        root["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新"
    )
    require(kind != "folder" or not root["is_root"], "INVALID_INPUT", "系统分区不能移入回收站", 422)
    fids = (
        list(
            tx.conn.execute(
                select(closure.c.descendant_id).where(
                    closure.c.library_id == tx.lid, closure.c.ancestor_id == id
                )
            ).scalars()
        )
        if kind == "folder"
        else []
    )
    query = select(notes).where(notes.c.library_id == tx.lid, notes.c.state == "active")
    rows = list(
        tx.conn.execute(
            query.where(notes.c.folder_id.in_(fids) if fids else notes.c.id == id)
        ).mappings()
    )
    for note in rows:
        tx.conn.execute(
            update(notes)
            .where(notes.c.id == note["id"])
            .values(
                state="trashed", trashed_at=now(), trash_group_id=id, revision=note["revision"] + 1
            )
        )
        tx.change("note", note["id"], note["revision"] + 1, "delete")
    if fids:
        for f in tx.conn.execute(
            select(folders).where(folders.c.id.in_(fids), folders.c.state == "active")
        ).mappings():
            tx.conn.execute(
                update(folders)
                .where(folders.c.id == f["id"])
                .values(
                    state="trashed", trashed_at=now(), trash_group_id=id, revision=f["revision"] + 1
                )
            )
            tx.change("folder", f["id"], f["revision"] + 1, "delete")
        tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"id": id, "notes": len(rows), "folders": len(fids)}


def restore(tx, id, kind, cmd):
    table = folders if kind == "folder" else notes
    root = (
        tx.conn.execute(select(table).where(table.c.id == id, table.c.library_id == tx.lid))
        .mappings()
        .first()
    )
    require(root and root["state"] == "trashed", "NOT_FOUND", "回收站中没有此对象", 404)
    require(
        root["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新"
    )
    require(root["trash_group_id"] == id, "INVALID_INPUT", "请先恢复所属文件夹", 422)
    parent = root["parent_id"] if kind == "folder" else root["folder_id"]
    catalog.folder(tx.conn, tx.lid, parent)
    for current, label in [(folders, "folder"), (notes, "note")]:
        rows = list(
            tx.conn.execute(
                select(current).where(
                    current.c.library_id == tx.lid,
                    current.c.trash_group_id == id,
                    current.c.state == "trashed",
                )
            ).mappings()
        )
        for item in rows:
            tx.conn.execute(
                update(current)
                .where(current.c.id == item["id"])
                .values(
                    state="active",
                    trashed_at=None,
                    trash_group_id=None,
                    revision=item["revision"] + 1,
                )
            )
            tx.change(label, item["id"], item["revision"] + 1)
    from app.modules.tasks.schema import task_links

    active_notes = select(notes.c.id).where(notes.c.library_id == tx.lid, notes.c.state == "active")
    tx.conn.execute(
        update(task_links).where(task_links.c.note_id.in_(active_notes)).values(is_broken=False)
    )
    tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"restored": True, "id": id}
