"""Reversible visibility changes; attachments and content remain intact."""

from contextlib import contextmanager
from datetime import timedelta
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import now, uid, digest, iso
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, closure
from .schema import notes, previews
from . import service


@contextmanager
def availability(tx, ids, available):
    from app.modules.tasks import service as tasks
    from app.modules.tasks.schema import task_links

    members = frozenset(ids)
    parent = getattr(tx, "availability_scope", None)
    if parent is not None:
        require(members <= parent[0] and available == parent[1],
                "INVALID_LINK", "Overlapping availability scope")
        yield
        return
    hook = getattr(tasks, "set_note_availability", None)
    if hook:
        tx.availability_scope = members, available
        try:
            with hook(tx, members, available):
                yield
        finally:
            del tx.availability_scope
        return
    # 02 合流前，禁止在未更新关联投影时提交。
    require(not tx.conn.scalar(select(task_links.c.task_id).where(
        task_links.c.note_id.in_(members)).limit(1)), "TASK_LINKS_PENDING",
        "Task link synchronization required")
    yield


def impact(tx, kind, target, *, recycling=False):
    from app.modules.assets.schema import links, assets, refs, uploads
    from app.modules.tasks.schema import task_links, tasks
    from app.modules.ai.schema import rules

    fs, ids, base = service.dependencies(tx, kind, target, recycling=recycling)

    def rows(*columns, where):
        return sorted(tuple(row) for row in tx.conn.execute(select(*columns).where(where)))

    dep = {
        "folders": rows(folders.c.id, folders.c.revision, where=folders.c.id.in_(fs)),
        "backlinks": rows(links.c.source_id, links.c.target_id, notes.c.revision,
                          where=(links.c.target_id.in_(ids) & (links.c.source_id == notes.c.id))),
        "tasks": list(map(tuple, tx.conn.execute(select(
            task_links.c.task_id, task_links.c.note_id, task_links.c.is_broken, tasks.c.revision
        ).outerjoin(tasks, tasks.c.id == task_links.c.task_id)
          .where(task_links.c.note_id.in_(ids)).order_by(task_links.c.task_id, task_links.c.note_id)))),
        "assets": rows(assets.c.id, assets.c.sha256, assets.c.state, where=assets.c.owner_note_id.in_(ids)),
        "uploads": rows(uploads.c.id, uploads.c.state, where=uploads.c.note_id.in_(ids)),
        "references": rows(refs.c.asset_id, refs.c.ref_kind, refs.c.ref_owner_id,
                           where=refs.c.asset_id.in_(select(assets.c.id).where(assets.c.owner_note_id.in_(ids)))),
        "rules": rows(rules.c.id, rules.c.revision,
                      where=rules.c.source_folder_id.in_(fs) | rules.c.target_folder_id.in_(fs)),
    }
    counts = {"notes": len(ids), **{key: len(value) for key, value in dep.items()}}
    if recycling and kind == "folder":
        all_folders, all_notes, _ = service.dependencies(tx, kind, target)
        counts["previously_trashed"] = len(all_notes) - len(ids)
        counts["previously_trashed_folders"] = len(all_folders) - len(fs)
    return digest([tx.lid, tx.epoch, kind, target, base, dep, counts]), counts


def preview(tx, cmd):
    kind, target = cmd.target_type, cmd.target_id
    root = catalog.folder(tx.conn, tx.lid, target) if kind=="folder" else service.get(tx.conn, tx.lid, target)
    signature, counts = impact(tx, kind, target, recycling=True)
    token, expires = uid(), now() + timedelta(minutes=5)
    tx.conn.execute(previews.insert().values(
        id=token, library_id=tx.lid, epoch=tx.epoch, target_type="recycle_"+kind,
        target_id=target, dependency_hash=signature, expires_at=expires))
    return dict(counts, preview_token=token, expected_revision=str(root["revision"]), expires_at=iso(expires))


def archive(tx, id, cmd, *, batch_id=None, undo_of=None):
    note = service.get(tx.conn, tx.lid, id)
    require(
        note["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "笔记已变化，请刷新"
    )
    require(bool(note["archived_at"]) != cmd.value, "NO_CHANGES", "归档状态未变化", 422)
    delta = ({"archived": [not cmd.value, cmd.value], "undo_of": undo_of} if undo_of else
             {"value": cmd.value, "previous": iso(note["archived_at"]), "batch_id": batch_id,
              "folder_id": note["folder_id"]})
    tx.event("note", id, "metadata" if undo_of else "archive",
             note["revision"], note["revision"] + 1, delta=delta)
    tx.conn.execute(
        update(notes)
        .where(notes.c.id == id)
        .values(archived_at=now() if cmd.value else None, revision=note["revision"] + 1)
    )
    tx.head["search_revision"] += 1
    tx.change("note", id, note["revision"] + 1)
    return {"id": id, "revision": str(note["revision"] + 1), "library_epoch":tx.epoch}


def trash(tx, id, kind, cmd):
    signature, _ = impact(tx, kind, id, recycling=True)
    require(tx.conn.scalar(select(previews.c.id).where(
        previews.c.id == cmd.preview_token, previews.c.library_id == tx.lid,
        previews.c.epoch == tx.epoch, previews.c.target_type == "recycle_"+kind,
        previews.c.target_id == id, previews.c.dependency_hash == signature,
        previews.c.expires_at > now())), "PREVIEW_CHANGED", "Recheck affected items")
    return recycle(tx, id, kind, cmd)


def recycle(tx, id, kind, cmd):
    root = (
        catalog.folder(tx.conn, tx.lid, id)
        if kind == "folder"
        else service.get(tx.conn, tx.lid, id)
    )
    require(
        root["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "对象已变化，请刷新"
    )
    require(kind != "folder" or not root["is_root"], "INVALID_INPUT", "系统分区不能移入回收站", 422)
    fids, ids, _ = service.dependencies(tx, kind, id, recycling=True)
    rows = list(tx.conn.execute(select(notes).where(
        notes.c.library_id == tx.lid, notes.c.id.in_(ids), notes.c.state == "active"
    )).mappings())
    with availability(tx, (row["id"] for row in rows), False):
        for note in rows:
            tx.conn.execute(
                update(notes)
                .where(notes.c.id == note["id"])
                .values(
                    state="trashed", trashed_at=now(), trash_group_id=id, revision=note["revision"] + 1
                )
            )
            tx.change("note", note["id"], note["revision"] + 1, "delete")
            tx.event("note",note["id"],"trash",note["revision"],note["revision"]+1,delta={"group":id})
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
    destination = cmd.target_folder_id or parent
    dest = catalog.folder(tx.conn, tx.lid, destination)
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
                    )
                )
        if destination != parent or cmd.new_name:
            from types import SimpleNamespace
            if kind == "note":
                require(not cmd.new_name, "INVALID_INPUT", "Rename notes after recovery", 422)
                # The original parent may itself be in another trash group.
                from app.modules.catalog.schema import sections
                inbox = tx.conn.scalar(select(sections.c.code).where(
                    sections.c.id == dest["section_id"])) == "inbox"
                tx.conn.execute(update(notes).where(notes.c.id == id).values(
                    folder_id=destination, manual_folder=True,
                    is_favorite=False if inbox else root["is_favorite"]))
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
