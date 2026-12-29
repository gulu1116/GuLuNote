"""Reversible visibility changes and confirmed, queued deletion."""

from contextlib import contextmanager
from itertools import batched
from types import SimpleNamespace

from sqlalchemy import case, select, update
from app.core.errors import require
from app.core.types import iso, name_parts, now
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, sections
from app.modules.tasks.service import set_note_availability
from app.worker.jobs import enqueue
from .schema import notes, previews
from . import editing, impact, service
from .previews import issue, matches


@contextmanager
def availability(tx, ids, available):
    members = frozenset(ids)
    parent = getattr(tx, "availability_scope", None)
    if parent is not None:
        require(members <= parent[0] and available == parent[1],
                "INVALID_LINK", "Overlapping availability scope")
        yield
        return
    tx.availability_scope = members, available
    try:
        with set_note_availability(tx, members, available):
            yield
    finally:
        del tx.availability_scope


def preview(tx, kind, target, *, recycling=False):
    scope = impact.load(tx, kind, target, recycling=recycling)
    signature, counts = impact.evaluate(tx, [scope])[target]
    token, expires = issue(tx, "recycle_" + kind if recycling else kind, target, signature)
    if recycling:
        return dict(counts, preview_token=token, expected_revision=str(scope.revision), expires_at=iso(expires))
    return {"preview_token": token, **counts, "warning": "永久删除，没有回收站"}


def delete_confirm(tx, cmd):
    p = tx.conn.execute(select(previews).where(
        previews.c.id == cmd.preview_token, previews.c.library_id == tx.lid, previews.c.epoch == tx.epoch,
    )).mappings().first()
    require(p and p["target_type"] in {"note", "folder", "trash_note", "trash_folder"}
            and p["expires_at"] > now(), "TREE_CHANGED", "删除预览已过期")
    scope = impact.load(tx, p["target_type"], p["target_id"])
    h, _ = impact.evaluate(tx, [scope])[scope.id]
    require(h == p["dependency_hash"], "TREE_CHANGED", "内容或附件已改变，请重新预览")
    return mark_deleting(tx, scope, cmd.operation_id)


def mark_deleting(tx, scope, operation_id):
    fs, ns = list(scope.folders), list(scope.notes)
    with availability(tx, ns, False):
        tx.conn.execute(update(notes).where(notes.c.id.in_(ns)).values(state="deleting"))
        if fs:
            tx.conn.execute(update(folders).where(folders.c.id.in_(fs)).values(state="deleting"))
        if ns:
            for hook in service.delete_hooks:
                hook(tx, ns)
            for group in batched(ns, 256):
                with tx.batch_log():
                    for id in group:
                        tx.change("note", id, 0, "delete")
    tx.bump_tree()
    jid = enqueue(tx, "delete", {"notes": ns, "folders": fs}, "delete:" + operation_id)
    return {"deletion_job_id": jid, "state": "deleting"}


def archive(tx, note, value, *, undo_of=None):
    require(bool(note["archived_at"]) != value, "NO_CHANGES", "归档状态未变化", 422)
    archive_many(tx, [note], value, undo_of=undo_of)
    return {"id": note["id"], "revision": str(int(note["revision"]) + 1), "library_epoch": tx.epoch}


def archive_many(tx, rows, value, *, batch_id=None, undo_of=None):
    for group in batched(rows, 256):
        stamps = {}
        with tx.batch_log():
            for note in group:
                nid, revision = note["id"], int(note["revision"])
                delta = ({"archived": [not value, value], "undo_of": undo_of} if undo_of else
                         {"value": value, "previous": note["archived_at"], "batch_id": batch_id,
                          "folder_id": note["folder_id"]})
                tx.event("note", nid, "metadata" if undo_of else "archive", revision, revision + 1, delta=delta)
                stamps[nid] = now() if value else None
                tx.change("note", nid, revision + 1)
            editing.revise_many(tx, stamps, {"archived_at": case(stamps, value=notes.c.id) if value else None})


def trash(tx, id, kind, cmd):
    scope = impact.load(tx, kind, id, recycling=True)
    signature, _ = impact.evaluate(tx, [scope])[id]
    require(matches(tx, cmd.preview_token, "recycle_" + kind, id, signature),
            "PREVIEW_CHANGED", "Recheck affected items")
    require(scope.revision == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新")
    return recycle(tx, scope)


def trash_members(tx, table, members, group=None):
    """A folder owns one trash group. Individually selected notes each own their group."""
    kind = "note" if table is notes else "folder"
    for batch in batched(members, 256):
        stamps = {}
        with tx.batch_log():
            for key, revision in batch:
                stamps[key] = now()
                tx.change(kind, key, revision + 1, "delete")
                if table is notes:
                    tx.event(kind, key, "trash", revision, revision + 1, delta={"group": group or key})
            tx.conn.execute(update(table).where(table.c.id.in_(stamps)).values(
                state="trashed", trashed_at=case(stamps, value=table.c.id),
                trash_group_id=group or table.c.id, revision=table.c.revision + 1,
            ))


def recycle(tx, scope):
    id = scope.id
    members = scope.notes.items()
    if len(scope.notes) > 1:
        # The folder membership index and the write query can yield different sync sequences.
        members = tx.conn.execute(select(notes.c.id, notes.c.revision).where(
            notes.c.library_id == tx.lid, notes.c.id.in_(scope.notes), notes.c.state == "active"
        )).all()
    with availability(tx, scope.notes, False):
        trash_members(tx, notes, members, id)
        if scope.folders:
            subfolders = tx.conn.execute(select(folders.c.id, folders.c.revision).where(
                folders.c.id.in_(scope.folders), folders.c.state == "active"
            ))
            trash_members(tx, folders, subfolders, id)
            tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"id": id, "notes": len(scope.notes), "folders": len(scope.folders)}


def restore(tx, id, kind, cmd):
    table = folders if kind == "folder" else notes
    parent_id = folders.c.parent_id if kind == "folder" else notes.c.folder_id
    root = tx.conn.execute(select(table.c.state, table.c.revision, table.c.trash_group_id, parent_id).where(
        table.c.id == id, table.c.library_id == tx.lid,
    )).mappings().first()
    require(root and root["state"] == "trashed", "NOT_FOUND", "回收站中没有此对象", 404)
    require(
        root["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新"
    )
    require(root["trash_group_id"] == id, "INVALID_INPUT", "请先恢复所属文件夹", 422)
    parent = root[parent_id]
    destination = cmd.target_folder_id or parent
    dest = catalog.folder(tx.conn, tx.lid, destination)
    inbox = tx.conn.scalar(select(sections.c.code).where(sections.c.id == dest["section_id"])) == "inbox"
    members = {
        current: dict(tx.conn.execute(select(current.c.id, current.c.revision).where(
            current.c.library_id == tx.lid, current.c.trash_group_id == id, current.c.state == "trashed",
        )).all()) for current in (folders, notes)
    }
    with availability(tx, members[notes], True):
        for current, rows in members.items():
            if rows:
                tx.conn.execute(update(current).where(current.c.id.in_(rows)).values(
                    state="active", trashed_at=None, trash_group_id=None, revision=current.c.revision + 1,
                    **({"is_favorite": False} if current is notes and inbox else {}),
                ))
        if destination != parent or cmd.new_name:
            if kind == "note":
                require(not cmd.new_name, "INVALID_INPUT", "Rename notes after recovery", 422)
                # The original parent may itself be in another trash group.
                tx.conn.execute(update(notes).where(notes.c.id == id).values(
                    folder_id=destination, manual_folder=True))
            else:
                revision = root["revision"] + 1
                if cmd.new_name:
                    # 允许已回收父目录下的组改名后移至新的有效位置。
                    name, key, hashed = name_parts(cmd.new_name)
                    require(not tx.conn.scalar(select(folders.c.id).where(
                        folders.c.parent_id.in_([parent, destination]), folders.c.id != id,
                        folders.c.name_key_hash == hashed)), "NAME_CONFLICT", "Rename the folder")
                    tx.conn.execute(update(folders).where(folders.c.id == id).values(
                        name=name, name_key=key, name_key_hash=hashed))
                if destination != parent:
                    catalog.modify(tx, id, SimpleNamespace(
                        expected_revision=revision, expected_tree_revision=tx.head["tree_revision"],
                        target_parent_id=destination), True, recovering=True)
        # Moving a recovered subtree can advance its descendants again.
        moved = kind == "folder" and destination != parent
        delta = {"group": id, "previous_parent": parent, "destination": destination}
        for current, rows in members.items():
            label = "note" if current is notes else "folder"
            if moved and rows:
                final = dict(tx.conn.execute(select(current.c.id, current.c.revision).where(
                    current.c.library_id == tx.lid, current.c.id.in_(rows),
                )).all())
            for group in batched(rows.items(), 256):
                with tx.batch_log():
                    for key, old in group:
                        revision = final[key] if moved else old + 1
                        if not (moved and current is folders and key == id):
                            tx.change(label, key, revision)
                        tx.event(label, key, "recover", old, revision, delta=delta)
    tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"restored": True, "id": id}
