"""Apply and undo confirmed suggestions through the normal note/catalog services."""

from itertools import batched

from sqlalchemy import select, update
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.infrastructure.schema import id_key
from app.modules.notes import editing, read as notes, tag_changes
from app.modules.catalog.queries import location, location_lookup, paths_for, tag_links
from app.modules.catalog.schema import note_tags
from app.modules.catalog.service import NoteDestinations, undo_created
from .commands import BATCH_LIMIT
from .schema import analyses, operations


def _target_id(cmd):
    return cmd.folder_id or (cmd.new_folder_proposal or {}).get("parent_id")


class _Folders:
    """Under the head lock, applying suggestions can add but cannot move existing folders."""

    def __init__(self, tx, commands, originals):
        self.tx = tx
        # MySQL ASCII keys cannot be compared with arbitrary input before item checks.
        targets = {id_key(fid) for fid in map(_target_id, commands) if isinstance(fid, str) and fid.isascii()}
        self.lookup = location_lookup(tx, targets)
        ids = targets.union(n["folder_id"] for n in originals)
        self.paths = paths_for(tx.conn, tx.lid, ids)

    def names(self, fid):
        # A newly created target belongs to the current savepoint only.
        path = self.paths.get(fid)
        if path is None:
            path = paths_for(self.tx.conn, self.tx.lid, [fid])[fid]
        return [f["name"] for f in path]

    def describe(self, row):
        fid = row["folder_id"]
        return dict(folder_id=fid, favorite=row["is_favorite"], path=self.names(fid))


def _applicable(tx, a, cmd, n, folders):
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
    target_id = _target_id(cmd)
    require(target_id is None or isinstance(target_id, str),
            "INVALID_INPUT", "请确认有效的新建目录建议", 422)
    snapshots = {f["folder_id"]: f for f in (a["result_json"] or {}).get("folder_context", [])}
    if target_id and (cmd.manual_selection or target_id in snapshots):
        names = folders.names(folders.lookup(target_id).id)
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


def _tag_links(tx, ids):
    # Undo records compare raw links. Metadata events include only visible library tags.
    grouped = {id: (set(), []) for id in ids}
    if grouped:
        for nid, tid, visible in tx.conn.execute(tag_links(tx.lid, grouped)):
            linked, displayed = grouped[nid]
            linked.add(tid)
            if visible is not None:
                displayed.append(visible)
    return grouped


def require_destination(folder):
    require(
        folder.code in {"work", "study", "life"},
        "INVALID_INPUT",
        "归类目标请选择工作、学习或生活目录",
        422,
    )
    return folder


def _target(tx, a, cmd, folders):
    if not (cmd.folder_id or cmd.new_folder_proposal):
        return None, []
    parent = require_destination(folders.lookup(_target_id(cmd)))
    if not cmd.new_folder_proposal:
        return parent, []
    created_folders = []
    proposal = cmd.new_folder_proposal
    require(
        not cmd.folder_id
        and (cmd.manual_selection or any(
            proposal.get("parent_id") == p.get("parent_id")
            and proposal.get("segments") == p.get("segments")
            for p in a["result_json"].get("new_folder_proposals", [])
        )),
        "INVALID_INPUT",
        "请确认有效的新建目录建议",
        422,
    )
    require(isinstance(proposal.get("segments"), list) and 1 <= len(proposal["segments"]) <= 3
            and all(isinstance(s, str) and 0 < len(s) <= 255 for s in proposal["segments"]),
            "INVALID_INPUT", "每次最多新建三级目录，请核对名称", 422)
    target = NoteDestinations(tx, root=parent).descend(
        parent.id, proposal["segments"], created=created_folders
    )
    return location(tx, target), created_folders


def apply_one(tx, analysis, cmd, note, operation_id, *, automatic=False):
    folders = _Folders(tx, [cmd], [note])
    _applicable(tx, analysis, cmd, note, folders)
    record = _apply(tx, cmd, analysis, note, operation_id, folders, automatic=automatic)
    _save_operations(tx, [record])
    return {"applied": True, "operation_id": operation_id}


def apply_analysis(tx, id, cmd):
    from .scope import check_apply

    note, analysis = check_apply(tx, id, cmd)
    return apply_one(tx, analysis, cmd, note, cmd.operation_id)


def apply_group(tx, items):
    """在同一个库头锁内先核对原始目录树，避免同组新建目录使其余建议过期。"""
    from .scope import apply_inputs, check_apply

    inputs = apply_inputs(tx, items)
    _, _, originals = inputs
    folders = _Folders(tx, items.values(), originals.values())
    ready, results, notes_seen = [], {}, set()
    for rid, cmd in items.items():
        try:
            require(cmd.library_epoch == tx.epoch
                    and cmd.authorization_version == str(tx.head["authorization_version"]),
                    "AUTHORIZATION_CHANGED", "资料库或权限已变化，请重新核对")
            note, a = check_apply(tx, rid, cmd, inputs)
            _applicable(tx, a, cmd, note, folders)
            require(note["id"] not in notes_seen, "DUPLICATE_NOTE", "同一篇只能应用一次")
            notes_seen.add(note["id"])
            ready.append((rid, cmd, a, note))
        except Problem as exc:
            results[rid] = {"error": exc.code}
    links = _tag_links(tx, (n["id"] for _, cmd, _, n in ready if cmd.tag_ids or cmd.tag_names))
    labels = tag_changes.TagNames(tx)
    for group in batched(ready, BATCH_LIMIT):
        labels.prepare(name for _, cmd, _, _ in group for name in cmd.tag_names)
        applied = []
        for rid, cmd, a, note in group:
            try:
                with tx.savepoint():
                    operation_id = uid()
                    names = labels.resolve(cmd.tag_names)
                    record = _apply(tx, cmd, a, note, operation_id, folders,
                                    links=links.get(note["id"]), names=names)
                labels.ids.update(names)
                applied.append(record)
                results[rid] = {"applied": True, "operation_id": operation_id}
            except Problem as exc:
                results[rid] = {"error": exc.code}
        if applied:
            _save_operations(tx, applied)
    return {"items": results}


def _apply(tx, cmd, a, n, operation_id, folders, *, links=None, names=None, automatic=False):
    if links is None and (cmd.tag_names or cmd.tag_ids):
        links = _tag_links(tx, [n["id"]])[n["id"]]
    existing_tags, visible = links or (set(), [])
    if names is None:
        names = tag_changes.TagNames(tx).resolve(cmd.tag_names)
    tag_ids = set(cmd.tag_ids).union(names.values())
    target, created_folders = _target(tx, a, cmd, folders)
    added = tag_ids - existing_tags
    moving = target and target.id != n["folder_id"]
    require(
        moving or added,
        "NO_CHANGES",
        "所选目录和标签已经应用，无需重复操作",
        422,
    )
    if automatic:
        after = n
        if moving:
            after = editing.revise(tx, n, editing.move_values(target, manual=False))
        if tag_ids:
            tag_changes.validate(tx, existing_tags | added, "标签不存在")
            tag_changes.update_links(tx, [n["id"]], added, set())
            after = editing.revise(tx, after, {})
    else:
        tag_changes.validate(tx, set(cmd.tag_ids), "Missing tags")
        move = editing.move_values(target) if moving else {}
        if tag_ids:
            n["tag_ids"] = visible
        after = {**n, **editing.amend(tx, n, move, tag_ids.difference(visible), set())}
    return dict(
        id=operation_id,
        library_id=tx.lid,
        epoch=tx.epoch,
        note_id=n["id"],
        request_id=a["id"],
        state="applied",
        created_at=now(),
        payload_json={
            "title": n["title"],
            "automatic": automatic,
            "before": folders.describe(n),
            "after": folders.describe(after),
            "added_tag_ids": sorted(added),
            "created_folders": created_folders,
        },
    )


def _save_operations(tx, applied):
    """Persist only successful entries. Later items use the original analysis snapshot."""
    ids = [row["request_id"] for row in applied]
    tx.conn.execute(update(analyses).where(analyses.c.id.in_(ids)).values(state="applied"))
    tx.conn.execute(operations.insert(), applied)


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
    note = notes.get(tx.conn, tx.lid, operation["note_id"], body=False)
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
    added = set(payload["added_tag_ids"])
    if added:
        existing = set(tx.conn.scalars(select(note_tags.c.tag_id).where(note_tags.c.note_id == note["id"])))
        require(added <= existing, "UNDO_CONFLICT", "部分标签之后已改变，请先核对标签")
    if moved:
        values = editing.move_values(location(tx, before["folder_id"]), undo=note, conflict="UNDO_CONFLICT")
        note = editing.revise(tx, note, values)
    if added:
        tag_changes.validate(tx, existing - added, "标签不存在")
        tag_changes.update_links(tx, [note["id"]], set(), added)
        note = editing.revise(tx, note, {})
    if favorite_changed:
        editing.flag(tx, note, "is_favorite", before["favorite"])
    undo_created(tx, payload["created_folders"])
    tx.conn.execute(update(operations).where(operations.c.id == id).values(state="reverted"))
    tx.conn.execute(
        update(analyses).where(analyses.c.id == operation["request_id"]).values(state="reverted")
    )
    return {"undone": True, "operation_id": id}
