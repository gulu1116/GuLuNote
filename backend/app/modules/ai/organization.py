"""Apply and undo confirmed suggestions through the normal note/catalog services."""

from sqlalchemy import select, update, delete
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.modules.notes import service as notes
from app.modules.notes.routes import Move, Tags, Flag
from app.modules.catalog.schema import note_tags, folders, closure
from app.modules.catalog.service import path
from .schema import analyses, operations


def _applicable(tx, id, cmd):
    a = tx.conn.execute(select(analyses).where(analyses.c.id == id)).mappings().first()
    require(a and a["state"] == "completed", "STALE_ANALYSIS", "分析不可应用")
    n = notes.get(tx.conn, tx.lid, a["note_id"])
    require(
        n["revision"] == int(cmd.source_revision) == a["source_revision"]
        and n["content_hash"] == cmd.content_hash == a["content_hash"]
        and int(cmd.tree_revision) == a["tree_revision"] == tx.head["tree_revision"],
        "STALE_ANALYSIS",
        "笔记或目录已变化，请重新分析",
    )
    require(
        cmd.folder_id or cmd.new_folder_proposal or cmd.tag_ids or cmd.tag_names,
        "NO_CHANGES",
        "请先选择要应用的目录或标签",
        422,
    )
    from app.modules.catalog.service import path

    target_id = cmd.folder_id or (cmd.new_folder_proposal or {}).get("parent_id")
    if target_id and cmd.manual_selection:
        require(cmd.target_path == [f["name"] for f in path(tx.conn, tx.lid, target_id)],
                "STALE_ANALYSIS", "所选路径已变化，请重新选择")
    snapshots = {f["folder_id"]: f for f in (a["result_json"] or {}).get("folder_context", [])}
    if target_id and target_id in snapshots:
        require(
            [f["name"] for f in path(tx.conn, tx.lid, target_id)] == snapshots[target_id]["path"],
            "STALE_ANALYSIS",
            "目标目录已变化，请重新确认位置",
        )
    source_folder = (a["result_json"] or {}).get("source_folder_id")
    require(
        not source_folder or source_folder == n["folder_id"],
        "STALE_ANALYSIS",
        "笔记位置已变化，请重新分析",
    )
    return a, n


def _tag_ids(tx, cmd):
    tag_ids = list(cmd.tag_ids)
    if cmd.tag_names:
        from app.modules.catalog.schema import tags
        from app.core.types import name_parts

        for name in cmd.tag_names:
            display, key, h = name_parts(name, 128)
            tid = tx.conn.scalar(
                select(tags.c.id).where(tags.c.library_id == tx.lid, tags.c.name_key_hash == h)
            )
            if not tid:
                tid = uid()
                tx.conn.execute(
                    tags.insert().values(
                        id=tid,
                        library_id=tx.lid,
                        name=display,
                        name_key=key,
                        name_key_hash=h,
                        revision=1,
                    )
                )
                tx.change("tag", tid, 1)
            tag_ids.append(tid)
    return tag_ids


def _target(tx, a, cmd):
    from .classification import destination
    if cmd.folder_id or cmd.new_folder_proposal:
        destination(tx, cmd.folder_id or cmd.new_folder_proposal.get("parent_id"))
    created_folders = []
    target = cmd.folder_id
    if cmd.new_folder_proposal:
        from app.modules.catalog import service as catalog
        from app.modules.catalog.schema import folders
        from app.core.types import name_parts

        proposal = cmd.new_folder_proposal
        require(
            not target
            and (cmd.manual_selection or any(
                proposal.get("parent_id") == p.get("parent_id")
                and proposal.get("segments") == p.get("segments")
                for p in a["result_json"].get("new_folder_proposals", [])
            )),
            "INVALID_INPUT",
            "请确认有效的新建目录建议",
            422,
        )
        target = catalog.folder(tx.conn, tx.lid, proposal["parent_id"])["id"]
        require(isinstance(proposal.get("segments"), list) and 1 <= len(proposal["segments"]) <= 3
                and all(isinstance(s, str) and 0 < len(s) <= 255 for s in proposal["segments"]),
                "INVALID_INPUT", "每次最多新建三级目录，请核对名称", 422)
        for segment in proposal["segments"]:
            display, key, h = name_parts(segment)
            existing = tx.conn.scalar(
                select(folders.c.id).where(
                    folders.c.library_id == tx.lid,
                    folders.c.parent_id == target,
                    folders.c.name_key_hash == h,
                    folders.c.state == "active",
                )
            )
            if existing:
                target = existing
            else:
                target = catalog.create(tx, target, display)["id"]
                created_folders.append(target)
    return target, created_folders


def apply_analysis(tx, id, cmd, automatic=False, db=None):
    a, n = _applicable(tx, id, cmd)
    return _apply(tx, id, cmd, a, n, automatic, db)


def apply_group(db, tx, items):
    """在同一个库头锁内先核对原始目录树，避免同组新建目录使其余建议过期。"""
    from .scope import check_apply

    ready, results, notes_seen = [], {}, set()
    for rid, cmd in items.items():
        try:
            require(cmd.library_epoch == tx.epoch
                    and cmd.authorization_version == str(tx.head["authorization_version"]),
                    "AUTHORIZATION_CHANGED", "资料库或权限已变化，请重新核对")
            check_apply(db, tx, rid, cmd)
            a, note = _applicable(tx, rid, cmd)
            require(note["id"] not in notes_seen, "DUPLICATE_NOTE", "同一篇只能应用一次")
            notes_seen.add(note["id"])
            ready.append((rid, cmd, a, note))
        except Problem as exc:
            results[rid] = {"error": exc.code}
    for rid, cmd, a, note in ready:
        head = tx.head.copy()
        try:
            with tx.conn.begin_nested():
                # 外层命令统一去重，每篇保留独立的可撤销记录。
                item = cmd.model_copy(update={"operation_id": uid()})
                results[rid] = _apply(tx, rid, item, a, note, False, db)
        except Problem as exc:
            tx.head = head
            results[rid] = {"error": exc.code}
    return {"items": results}


def _apply(tx, id, cmd, a, n, automatic, db):
    tag_ids = _tag_ids(tx, cmd)
    target, created_folders = _target(tx, a, cmd)
    rev = n["revision"]
    before = {
        "folder_id": n["folder_id"],
        "favorite": n["is_favorite"],
        "path": [f["name"] for f in path(tx.conn, tx.lid, n["folder_id"])],
    }
    from app.modules.catalog.schema import note_tags

    existing_tags = list(
        tx.conn.execute(select(note_tags.c.tag_id).where(note_tags.c.note_id == n["id"])).scalars()
    )
    require(
        (target and target != n["folder_id"]) or set(tag_ids) - set(existing_tags),
        "NO_CHANGES",
        "所选目录和标签已经应用，无需重复操作",
        422,
    )
    if db is not None:
        from app.modules.notes import editing
        from app.modules.notes.routes import Metadata

        patch = Metadata(
            operation_id=cmd.operation_id, library_id=cmd.library_id, library_epoch=tx.epoch,
            expected_revision=str(rev), edit_token=cmd.edit_token,
            expected_tree_revision=str(tx.head["tree_revision"]),
            target_folder_id=target if target != n["folder_id"] else None, add_tag_ids=tag_ids)
        editing.patch(db, tx, editing.detail(db, tx.conn, tx.library, n["id"]), patch)
    elif target and target != n["folder_id"]:
        r = notes.metadata(
            tx,
            n["id"],
            Move(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                expected_revision=str(rev),
                target_folder_id=target,
            ),
            "move",
            manual=not automatic,
        )
        rev = int(r["revision"])
    if tag_ids and db is None:
        from app.modules.catalog.schema import note_tags

        existing = list(
            tx.conn.execute(
                select(note_tags.c.tag_id).where(note_tags.c.note_id == n["id"])
            ).scalars()
        )
        notes.metadata(
            tx,
            n["id"],
            Tags(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                expected_revision=str(rev),
                tag_ids=existing + tag_ids,
            ),
            "tags",
        )
    tx.conn.execute(update(analyses).where(analyses.c.id == id).values(state="applied"))
    after = notes.get(tx.conn, tx.lid, n["id"])
    tx.conn.execute(
        operations.insert().values(
            id=cmd.operation_id,
            library_id=tx.lid,
            epoch=tx.epoch,
            note_id=n["id"],
            request_id=id,
            state="applied",
            created_at=now(),
            payload_json={
                "title": n["title"],
                "automatic": automatic,
                "before": before,
                "after": {
                    "folder_id": after["folder_id"],
                    "favorite": after["is_favorite"],
                    "path": [f["name"] for f in path(tx.conn, tx.lid, after["folder_id"])],
                },
                "added_tag_ids": sorted(set(tag_ids) - set(existing_tags)),
                "created_folders": created_folders,
            },
        )
    )
    return {"applied": True, "operation_id": cmd.operation_id}


def undo(tx, id, cmd):
    operation = (
        tx.conn.execute(
            select(operations).where(operations.c.id == id, operations.c.library_id == tx.lid)
        )
        .mappings()
        .first()
    )
    require(operation, "NOT_FOUND", "整理记录不存在", 404)
    require(
        operation["epoch"] == tx.epoch,
        "LIBRARY_EPOCH_CHANGED",
        "恢复前的操作只供查阅，不能直接撤销",
    )
    if operation["state"] == "reverted":
        return {"undone": True, "operation_id": id}
    note = notes.get(tx.conn, tx.lid, operation["note_id"])
    payload = operation["payload_json"]
    before, after = payload["before"], payload["after"]
    moved = before["folder_id"] != after["folder_id"]
    favorite_changed = before["favorite"] != after["favorite"]
    require(
        not moved or note["folder_id"] == after["folder_id"],
        "UNDO_CONFLICT",
        "笔记之后又被移动，请先核对位置",
    )
    require(
        not favorite_changed or note["is_favorite"] == after["favorite"],
        "UNDO_CONFLICT",
        "收藏状态之后已改变",
    )
    current_tags = set(
        tx.conn.execute(
            select(note_tags.c.tag_id).where(note_tags.c.note_id == note["id"])
        ).scalars()
    )
    added = set(payload["added_tag_ids"])
    require(added <= current_tags, "UNDO_CONFLICT", "部分标签之后已改变，请先核对标签")
    if moved:
        notes.check_undo_move(tx, note, before["folder_id"], "UNDO_CONFLICT")
        notes.metadata(
            tx,
            note["id"],
            Move(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                expected_revision=str(note["revision"]),
                target_folder_id=before["folder_id"],
            ),
            "move",
        )
        note = notes.get(tx.conn, tx.lid, note["id"])
    if added:
        notes.metadata(
            tx,
            note["id"],
            Tags(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                expected_revision=str(note["revision"]),
                tag_ids=sorted(current_tags - added),
            ),
            "tags",
        )
        note = notes.get(tx.conn, tx.lid, note["id"])
    if favorite_changed:
        notes.metadata(
            tx,
            note["id"],
            Flag(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                expected_revision=str(note["revision"]),
                value=before["favorite"],
            ),
            "favorite",
        )
    from app.modules.notes.schema import notes as nt

    for fid in reversed(payload["created_folders"]):
        row = tx.conn.execute(select(folders).where(folders.c.id == fid)).mappings().first()
        if (
            not row
            or row["state"] != "active"
            or row["revision"] != 1
            or tx.conn.scalar(select(nt.c.id).where(nt.c.folder_id == fid).limit(1))
            or tx.conn.scalar(select(folders.c.id).where(folders.c.parent_id == fid).limit(1))
        ):
            continue
        tx.conn.execute(delete(closure).where(closure.c.descendant_id == fid))
        tx.conn.execute(delete(folders).where(folders.c.id == fid))
        tx.change("folder", fid, 0, "delete")
        tx.bump_tree()
    tx.conn.execute(update(operations).where(operations.c.id == id).values(state="reverted"))
    tx.conn.execute(
        update(analyses).where(analyses.c.id == operation["request_id"]).values(state="reverted")
    )
    return {"undone": True, "operation_id": id}
