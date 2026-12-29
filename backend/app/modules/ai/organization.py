"""Apply and undo confirmed suggestions through the normal note/catalog services."""

from sqlalchemy import select, update, delete
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.modules.notes import editing, service as notes
from app.modules.catalog.schema import note_tags, folders, closure
from app.modules.catalog.service import path, paths_for
from app.modules.notes.commands import Metadata
from .schema import analyses, operations


def _applicable(tx, a, cmd, n):
    require(a and a["state"] == "completed", "STALE_ANALYSIS", "分析不可应用")
    require(
        n["id"] == a["note_id"] and int(n["revision"]) == int(cmd.source_revision) == a["source_revision"]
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
    target_id = cmd.folder_id or (cmd.new_folder_proposal or {}).get("parent_id")
    snapshots = {f["folder_id"]: f for f in (a["result_json"] or {}).get("folder_context", [])}
    if target_id and (cmd.manual_selection or target_id in snapshots):
        names = [f["name"] for f in path(tx.conn, tx.lid, target_id)]
        if cmd.manual_selection:
            require(cmd.target_path == names, "STALE_ANALYSIS", "所选路径已变化，请重新选择")
        if target_id in snapshots:
            require(names == snapshots[target_id]["path"], "STALE_ANALYSIS", "目标目录已变化，请重新确认位置")
    source_folder = (a["result_json"] or {}).get("source_folder_id")
    require(
        not source_folder or source_folder == n["folder_id"],
        "STALE_ANALYSIS",
        "笔记位置已变化，请重新分析",
    )


def current_tags(tx, ids):
    result = {id: set() for id in ids}
    if result:
        for nid, tid in tx.conn.execute(select(note_tags.c.note_id, note_tags.c.tag_id).where(
            note_tags.c.note_id.in_(result)
        )):
            result[nid].add(tid)
    return result


def _target(tx, a, cmd):
    from .classification import destination
    if cmd.folder_id or cmd.new_folder_proposal:
        parent = destination(tx, cmd.folder_id or cmd.new_folder_proposal.get("parent_id"))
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
        target = parent["id"]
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


def apply_automatic(tx, analysis, cmd, note):
    _applicable(tx, analysis, cmd, note)
    return _apply(tx, cmd, analysis, note, automatic=True)


def apply_analysis(db, tx, id, cmd):
    from .scope import check_apply

    note = check_apply(db, tx, id, cmd)
    analysis = tx.conn.execute(select(analyses).where(analyses.c.id == id)).mappings().first()
    _applicable(tx, analysis, cmd, note)
    note.update(editing.labels(tx.conn, tx.lid, [note["id"]])[note["id"]])
    return _apply(tx, cmd, analysis, note)


def apply_group(db, tx, items):
    """在同一个库头锁内先核对原始目录树，避免同组新建目录使其余建议过期。"""
    from .scope import apply_inputs, check_apply

    inputs = apply_inputs(db, tx, items)
    analyses_by_id = {a["id"]: a for a in tx.conn.execute(
        select(analyses).where(analyses.c.id.in_(items))
    ).mappings()}
    ready, results, notes_seen = [], {}, set()
    for rid, cmd in items.items():
        try:
            require(cmd.library_epoch == tx.epoch
                    and cmd.authorization_version == str(tx.head["authorization_version"]),
                    "AUTHORIZATION_CHANGED", "资料库或权限已变化，请重新核对")
            note = check_apply(db, tx, rid, cmd, inputs)
            a = analyses_by_id.get(rid)
            _applicable(tx, a, cmd, note)
            require(note["id"] not in notes_seen, "DUPLICATE_NOTE", "同一篇只能应用一次")
            notes_seen.add(note["id"])
            ready.append((rid, cmd, a, note))
        except Problem as exc:
            results[rid] = {"error": exc.code}
    labels = editing.labels(tx.conn, tx.lid, notes_seen)
    existing = current_tags(tx, notes_seen)
    for rid, cmd, a, note in ready:
        note.update(labels[note["id"]])
        head = tx.head.copy()
        try:
            with tx.conn.begin_nested():
                # 外层命令统一去重，每篇保留独立的可撤销记录。
                item = cmd.model_copy(update={"operation_id": uid()})
                results[rid] = _apply(tx, item, a, note, existing[note["id"]])
        except Problem as exc:
            tx.head = head
            results[rid] = {"error": exc.code}
    return {"items": results}


def _apply(tx, cmd, a, n, existing_tags=None, *, automatic=False):
    if existing_tags is None:
        existing_tags = current_tags(tx, [n["id"]])[n["id"]]
    tag_ids = [*cmd.tag_ids, *(editing.tag_id(tx, name) for name in cmd.tag_names)]
    target, created_folders = _target(tx, a, cmd)
    added = set(tag_ids) - existing_tags
    require(
        (target and target != n["folder_id"]) or added,
        "NO_CHANGES",
        "所选目录和标签已经应用，无需重复操作",
        422,
    )
    if automatic:
        after = n
        if target and target != n["folder_id"]:
            after = editing.revise(tx, n, editing.move_values(tx, n, target, manual=False))
        if tag_ids:
            editing.validate_tags(tx, existing_tags | added, "标签不存在")
            editing.apply_tags(tx, n["id"], added, set())
            after = editing.revise(tx, after, {})
    else:
        patch = Metadata(
            operation_id=cmd.operation_id, library_id=cmd.library_id, library_epoch=tx.epoch,
            expected_revision=n["revision"], edit_token=cmd.edit_token,
            expected_tree_revision=str(tx.head["tree_revision"]),
            target_folder_id=target if target != n["folder_id"] else None, add_tag_ids=tag_ids)
        after = {**n, **editing.amend(tx, n, patch)}
    tx.conn.execute(update(analyses).where(analyses.c.id == a["id"]).values(state="applied"))
    paths = paths_for(tx.conn, tx.lid, [n["folder_id"], after["folder_id"]])

    def location(row):
        return dict(folder_id=row["folder_id"], favorite=row["is_favorite"],
                    path=[f["name"] for f in paths[row["folder_id"]]])

    tx.conn.execute(
        operations.insert().values(
            id=cmd.operation_id,
            library_id=tx.lid,
            epoch=tx.epoch,
            note_id=n["id"],
            request_id=a["id"],
            state="applied",
            created_at=now(),
            payload_json={
                "title": n["title"],
                "automatic": automatic,
                "before": location(n),
                "after": location(after),
                "added_tag_ids": sorted(added),
                "created_folders": created_folders,
            },
        )
    )
    return {"applied": True, "operation_id": cmd.operation_id}


def undo(tx, id):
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
    existing = current_tags(tx, [note["id"]])[note["id"]]
    added = set(payload["added_tag_ids"])
    require(added <= existing, "UNDO_CONFLICT", "部分标签之后已改变，请先核对标签")
    if moved:
        values = editing.move_values(tx, note, before["folder_id"], conflict="UNDO_CONFLICT")
        note = editing.revise(tx, note, values)
    if added:
        editing.validate_tags(tx, existing - added, "标签不存在")
        editing.apply_tags(tx, note["id"], set(), added)
        note = editing.revise(tx, note, {})
    if favorite_changed:
        editing.flag(tx, note, "is_favorite", before["favorite"])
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
