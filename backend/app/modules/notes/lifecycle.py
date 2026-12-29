"""Reversible visibility changes and confirmed, queued deletion."""

from contextlib import contextmanager
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import now, iso
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, sections
from .schema import notes, previews
from . import impact, service
from .previews import issue, matches
from app.worker.jobs import enqueue


@contextmanager
def availability(tx, ids, available):
    from app.modules.tasks.service import set_note_availability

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
            for id in ns:
                tx.change("note", id, 0, "delete")
    tx.bump_tree()
    jid = enqueue(tx, "delete", {"notes": ns, "folders": fs}, "delete:" + operation_id)
    return {"deletion_job_id": jid, "state": "deleting"}


def archive(tx, note, value, *, batch_id=None, undo_of=None):
    id, revision = note["id"], int(note["revision"])
    require(bool(note["archived_at"]) != value, "NO_CHANGES", "归档状态未变化", 422)
    delta = ({"archived": [not value, value], "undo_of": undo_of} if undo_of else
             {"value": value, "previous": note["archived_at"], "batch_id": batch_id,
              "folder_id": note["folder_id"]})
    tx.event("note", id, "metadata" if undo_of else "archive", revision, revision + 1, delta=delta)
    tx.conn.execute(update(notes).where(notes.c.id == id).values(
        archived_at=now() if value else None, revision=revision + 1
    ))
    tx.head["search_revision"] += 1
    tx.change("note", id, revision + 1)
    return {"id": id, "revision": str(revision + 1), "library_epoch": tx.epoch}


def trash(tx, id, kind, cmd):
    scope = impact.load(tx, kind, id, recycling=True)
    signature, _ = impact.evaluate(tx, [scope])[id]
    require(matches(tx, cmd.preview_token, "recycle_" + kind, id, signature),
            "PREVIEW_CHANGED", "Recheck affected items")
    require(scope.revision == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新")
    return recycle(tx, scope)


def recycle(tx, scope):
    id = scope.id
    members = scope.notes.items()
    if len(scope.notes) > 1:
        # The folder membership index and the write query can yield different sync sequences.
        members = tx.conn.execute(select(notes.c.id, notes.c.revision).where(
            notes.c.library_id == tx.lid, notes.c.id.in_(scope.notes), notes.c.state == "active"
        )).all()
    with availability(tx, scope.notes, False):
        for nid, revision in members:
            tx.conn.execute(update(notes).where(notes.c.id == nid).values(
                state="trashed", trashed_at=now(), trash_group_id=id, revision=revision + 1))
            tx.change("note", nid, revision + 1, "delete")
            tx.event("note", nid, "trash", revision, revision + 1, delta={"group": id})
        if scope.folders:
            for fid, revision in tx.conn.execute(select(folders.c.id, folders.c.revision).where(
                folders.c.id.in_(scope.folders), folders.c.state == "active"
            )):
                tx.conn.execute(update(folders).where(folders.c.id == fid).values(
                    state="trashed", trashed_at=now(), trash_group_id=id, revision=revision + 1))
                tx.change("folder", fid, revision + 1, "delete")
            tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"id": id, "notes": len(scope.notes), "folders": len(scope.folders)}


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
    destination = cmd.target_folder_id or parent
    dest = catalog.folder(tx.conn, tx.lid, destination)
    inbox = tx.conn.scalar(select(sections.c.code).where(sections.c.id == dest["section_id"])) == "inbox"
    members = tx.conn.scalars(select(notes.c.id).where(
        notes.c.library_id == tx.lid, notes.c.trash_group_id == id, notes.c.state == "trashed"))
    with availability(tx, members, True):
        restored = {}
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
            restored[label] = rows
            for item in rows:
                tx.conn.execute(
                    update(current)
                    .where(current.c.id == item["id"])
                    .values(
                        state="active",
                        trashed_at=None,
                        trash_group_id=None,
                        revision=item["revision"] + 1,
                        **({"is_favorite": False} if label == "note" and inbox else {}),
                    )
                )
        if destination != parent or cmd.new_name:
            from types import SimpleNamespace
            if kind == "note":
                require(not cmd.new_name, "INVALID_INPUT", "Rename notes after recovery", 422)
                # The original parent may itself be in another trash group.
                tx.conn.execute(update(notes).where(notes.c.id == id).values(
                    folder_id=destination, manual_folder=True))
            else:
                revision = root["revision"] + 1
                if cmd.new_name:
                    # 允许已回收父目录下的组改名后移至新的有效位置。
                    from app.core.types import name_parts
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
        # Publish only the final revision while the library lock is still held.
        for current, label in [(folders, "folder"), (notes, "note")]:
            rows = restored[label]
            final = dict(tx.conn.execute(select(current.c.id, current.c.revision).where(
                current.c.library_id == tx.lid,
                current.c.id.in_([item["id"] for item in rows]))).all())
            for item in rows:
                key = item["id"]
                if not (label == "folder" and key == id and destination != parent):
                    tx.change(label, key, final[key])
                tx.event(label, key, "recover", item["revision"], final[key],
                         delta={"group":id, "previous_parent":parent, "destination":destination})
    tx.bump_tree()
    tx.head["search_revision"] += 1
    return {"restored": True, "id": id}
