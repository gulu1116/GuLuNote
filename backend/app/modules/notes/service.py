from app.worker.registry import handlers
from datetime import timedelta
from sqlalchemy import select, update, delete
from app.core.errors import require, Problem
from app.core.types import uid, now, iso, content_hash, digest
from app.infrastructure.schema import cursors, settings, tombstones
from app.modules.catalog.schema import folders, sections, closure, note_tags
from app.modules.catalog.queries import blocked_descendants
from app.modules.catalog.service import folder, require_folder
from app.worker.queue import enqueue, publish
from .document_parser import parse
from .schema import notes, versions, previews

save_hooks = []
version_hooks = []
delete_hooks = []


def get_many(c, lid, ids, *, check_only=False):
    """One snapshot, with the same first error as reading notes in caller order."""
    ids = list(ids)
    if not ids:
        return []
    query = select(notes.c.id, notes.c.state) if check_only else select(notes)
    rows = c.execute(
        query.add_columns(
            folders.c.id.label("folder"),
            notes.c.folder_id.in_(blocked_descendants()).label("blocked"),
        ).outerjoin(folders, (folders.c.id == notes.c.folder_id) & (folders.c.library_id == lid))
        .where(notes.c.library_id == lid, notes.c.id.in_(ids))
    ).mappings()
    found = {n["id"]: n for n in rows}
    result = []
    for id in ids:
        n = found.get(id)
        if not n:
            deleted = c.scalar(select(tombstones.c.entity_id).where(
                tombstones.c.library_id == lid, tombstones.c.entity_id == id
            ))
            raise Problem(
                "NOTE_DELETED" if deleted else "NOT_FOUND",
                "笔记已删除" if deleted else "笔记不存在",
                410 if deleted else 404,
            )
        require(n["state"] == "active", "NOTE_DELETED", "笔记已删除或正在删除", 410)
        require_folder(n["folder"], n["blocked"])
        if not check_only:
            result.append({k: v for k, v in n.items() if k not in ("folder", "blocked")})
    return result


def get(c, lid, id):
    return get_many(c, lid, [id])[0]


def public(n, body=True):
    d = dict(n)
    d["revision"] = str(d["revision"])
    for k in ["created_at", "updated_at", "archived_at", "trashed_at"]:
        d[k] = iso(d[k])
    d["content_updated_at"] = iso(d.get("content_updated_at"))
    if not body:
        d.pop("markdown", None)
    return d


def setting(c, lid, key, default):
    r = c.execute(
        select(settings.c.value_json).where(settings.c.library_id == lid, settings.c.key == key)
    ).first()
    return r[0] if r else default


def run_save_hooks(tx, n):
    document = parse(n["markdown"], with_todos=True)
    for hook in save_hooks:
        hook(tx, n, document)
    return document.asset_ids


def create(tx, cmd, id=None):
    inbox_root = tx.conn.scalar(
        select(sections.c.root_folder_id).where(
            sections.c.library_id == tx.lid, sections.c.code == "inbox"
        )
    )
    fid = cmd.folder_id or inbox_root
    folder(tx.conn, tx.lid, fid)
    id = id or uid()
    title = cmd.title.strip() or "未命名笔记"
    n = dict(
        id=id,
        library_id=tx.lid,
        folder_id=fid,
        title=title,
        markdown=cmd.markdown,
        content_hash=content_hash(title, cmd.markdown),
        revision=1,
        is_favorite=False,
        is_pinned=False,
        manual_folder=fid != inbox_root,
        state="active",
        created_at=now(),
        updated_at=now(),
    )
    n["content_updated_at"] = n["updated_at"]
    tx.conn.execute(notes.insert().values(**n))
    run_save_hooks(tx, n)
    tx.head["search_revision"] += 1
    tx.event("note", id, "create", None, 1)
    tx.change("note", id, 1)
    return {"id": id, "revision": "1"}


def save(tx, original, cmd, *, user_edit=False):
    id, revision = original["id"], int(original["revision"])
    key = (
        (cursors.c.library_id == tx.lid)
        & (cursors.c.epoch == tx.epoch)
        & (cursors.c.writer_id == cmd.writer_id)
        & (cursors.c.note_id == id)
    )
    last = tx.conn.scalar(select(cursors.c.last_seq).where(key))
    require(
        last is None or int(cmd.client_seq) > last,
        "STALE_CLIENT_OPERATION",
        "旧保存序号已停止，草稿仍可取出",
    )
    require(
        int(cmd.base_revision) == revision, "REVISION_CONFLICT", "Export the draft and refresh"
    )
    title = cmd.title.strip() or "未命名笔记"
    title_changed = original["title"] != title
    previous = original["markdown"]
    changed = previous != cmd.markdown
    values = dict(title=title, revision=revision + 1, content_hash=content_hash(title, cmd.markdown))
    if changed:
        stamp = now()
        values.update(markdown=cmd.markdown, updated_at=stamp, content_updated_at=stamp, content_inferred=False)
    n = {**original, **values}
    if changed:
        if user_edit:
            from app.modules.reflection.activity import record
            from app.modules.writing.service import achieve
            record(tx, id, previous, n["markdown"], edited_at=cmd.edited_at)
            achieve(tx, n)
        asset_ids = run_save_hooks(tx, n)
    else:
        from app.modules.search.service import index
        document = parse(n["markdown"])
        index(tx, n, document)
        asset_ids = document.asset_ids
    tx.conn.execute(update(notes).where(notes.c.id == id).values(**values))
    snapshot = None
    if cmd.save_kind == "manual":
        latest = tx.conn.scalar(
            select(versions.c.content_hash)
            .where(versions.c.note_id == id, versions.c.kind == "manual")
            .order_by(versions.c.created_at.desc(), versions.c.id.desc())
            .limit(1)
        )
        if latest != n["content_hash"]:
            snapshot = snapshot_version(tx, n, cmd.operation_id, "manual", asset_ids)
            from .history_limit import rotate

            rotate(tx, id, setting(tx.conn, tx.lid, "version_limit", 20))
    if last is None:
        tx.conn.execute(
            cursors.insert().values(
                library_id=tx.lid,
                epoch=tx.epoch,
                writer_id=cmd.writer_id,
                note_id=id,
                last_seq=int(cmd.client_seq),
            )
        )
    else:
        tx.conn.execute(update(cursors).where(key).values(last_seq=int(cmd.client_seq)))
    tx.head["search_revision"] += 1
    tx.change("note", id, n["revision"])
    stamp = now()
    tx.event("note", id, "save", n["revision"] - 1, n["revision"],
             delta={"content_hash": n["content_hash"] , "body_changed": changed, "title_changed": title_changed}, at=stamp)
    return dict(
        note_id=id,
        revision=str(n["revision"]),
        accepted_client_seq=cmd.client_seq,
        saved_at=iso(stamp),
        writer_id=cmd.writer_id, operation_id=cmd.operation_id,
        snapshot_created=bool(snapshot),
        snapshot_id=snapshot,
        overwrote_newer_revision=False,
    )


def snapshot_version(tx, n, op, kind, asset_ids=None):
    vid = uid()
    tx.conn.execute(versions.insert().values(
        id=vid, note_id=n["id"], library_id=tx.lid, title=n["title"], markdown=n["markdown"],
        content_hash=n["content_hash"], operation_id=op, created_at=now(), kind=kind,
    ))
    if asset_ids is None:
        asset_ids = parse(n["markdown"]).asset_ids
    for hook in version_hooks:
        hook(tx, asset_ids, vid)
    return vid


def restore(tx, current, version, op, previous_ids, document):
    from app.modules.assets.service import saved
    from app.modules.search.service import index

    id = current["id"]
    revision = int(current["revision"]) + 1
    snapshot = snapshot_version(tx, current, op, "before_restore", previous_ids)
    stamp = now()
    values = dict(
        title=version["title"], markdown=version["markdown"], content_hash=version["content_hash"],
        revision=revision, updated_at=stamp, content_updated_at=stamp, content_inferred=False,
    )
    restored = {**current, **values}
    saved(tx, restored, document)
    index(tx, restored, document)
    tx.conn.execute(update(notes).where(notes.c.id == id).values(**values))
    tx.head["search_revision"] += 1
    tx.change("note", id, revision)
    event_id = tx.event("note", id, "restore", revision - 1, revision,
             delta={"version_id": version["id"], "snapshot_id": snapshot})
    return {"id": id, "revision": str(revision), "snapshot_id": snapshot, "event_id": event_id}


def check_undo_move(tx, note, target_id, conflict):
    target = folder(tx.conn, tx.lid, target_id)
    if note["is_favorite"]:
        section = tx.conn.scalar(select(sections.c.code).where(sections.c.id == target["section_id"]))
        require(section != "inbox", conflict, "移动会清除收藏，请先处理收藏")


def metadata(tx, id, cmd, kind, manual=True):
    n = get(tx.conn, tx.lid, id)
    require(n["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "笔记已变化，请刷新")
    vals = {}
    if kind == "move":
        f = folder(tx.conn, tx.lid, cmd.target_folder_id)
        vals["folder_id"] = f["id"]
        if f["id"] != n["folder_id"]:
            vals["manual_folder"] = manual
        if (
            tx.conn.scalar(select(sections.c.code).where(sections.c.id == f["section_id"]))
            == "inbox"
        ):
            vals["is_favorite"] = False
    elif kind == "tags":
        from app.modules.catalog.schema import tags

        ids = sorted(set(cmd.tag_ids))
        found = set(
            tx.conn.execute(
                select(tags.c.id).where(tags.c.library_id == tx.lid, tags.c.id.in_(ids))
            ).scalars()
        )
        require(found == set(ids), "INVALID_INPUT", "标签不存在", 422)
        tx.conn.execute(delete(note_tags).where(note_tags.c.note_id == id))
        if ids:
            tx.conn.execute(
                note_tags.insert(), [dict(note_id=id, tag_id=t, library_id=tx.lid) for t in ids]
            )
    else:
        if kind == "favorite" and cmd.value:
            f = folder(tx.conn, tx.lid, n["folder_id"])
            require(
                tx.conn.scalar(select(sections.c.code).where(sections.c.id == f["section_id"]))
                != "inbox",
                "INVALID_INPUT",
                "待整理区不支持收藏",
                422,
            )
        vals["is_favorite" if kind == "favorite" else "is_pinned"] = cmd.value
    vals.update(revision=n["revision"] + 1)
    tx.conn.execute(update(notes).where(notes.c.id == id).values(**vals))
    tx.head["search_revision"] += 1
    tx.change("note", id, vals["revision"])
    return {"id": id, "revision": str(vals["revision"])}


def dependencies(tx, kind, id, *, recycling=False):
    fs = []
    trashed = kind.startswith("trash_")
    kind = kind.removeprefix("trash_")
    if kind == "folder":
        f = (
            tx.conn.execute(
                select(folders).where(folders.c.id == id, folders.c.library_id == tx.lid)
            )
            .mappings()
            .first()
            if trashed
            else folder(tx.conn, tx.lid, id)
        )
        require(
            f and (not trashed or f["state"] == "trashed"), "NOT_FOUND", "回收站对象不存在", 404
        )
        require(not f["is_root"], "ROOT_PROTECTED", "系统根不可删除")
        descendants = tx.conn.execute(
            select(folders.c.id, folders.c.state)
            .join(closure, closure.c.descendant_id == folders.c.id)
            .where(closure.c.ancestor_id == id, closure.c.library_id == tx.lid,
                   folders.c.library_id == tx.lid)
        ).all()
        members = tx.conn.execute(
            select(notes.c.id, notes.c.revision, notes.c.state).where(
                notes.c.library_id == tx.lid,
                notes.c.folder_id.in_([fid for fid, _ in descendants]))
        ).all()
        require(all(state != "deleting" for _, state in descendants)
                and all(state != "deleting" for _, _, state in members),
                "DELETE_IN_PROGRESS", "子项正在清理，请完成后重新预览")
        fs = [fid for fid, state in descendants if not recycling or state == "active"]
        ns = [(nid, rev) for nid, rev, state in members if not recycling or state == "active"]
    else:
        n = (
            tx.conn.execute(select(notes).where(notes.c.id == id, notes.c.library_id == tx.lid))
            .mappings()
            .first()
            if trashed
            else get(tx.conn, tx.lid, id)
        )
        require(
            n and (not trashed or n["state"] == "trashed"), "NOT_FOUND", "回收站对象不存在", 404
        )
        ns = [(id, n["revision"])]
    ids = [n[0] for n in ns]
    vs = list(tx.conn.execute(select(versions.c.id).where(versions.c.note_id.in_(ids))).scalars())
    extra = []
    from app.infrastructure.schema import metadata as tables

    if "assets" in tables.tables:
        a = tables.tables["assets"]
        extra = [
            tuple(r)
            for r in tx.conn.execute(select(a.c.id, a.c.state).where(a.c.owner_note_id.in_(ids)))
        ]
    return (
        fs,
        ids,
        digest(
            [tx.head["tree_revision"], sorted(tuple(row) for row in ns), sorted(vs), sorted(extra)]
        ),
    )


def preview(tx, cmd):
    from .lifecycle import impact
    h, counts = impact(tx, cmd.target_type, cmd.target_id)
    id = uid()
    tx.conn.execute(
        previews.insert().values(
            id=id,
            library_id=tx.lid,
            epoch=tx.epoch,
            target_type=cmd.target_type,
            target_id=cmd.target_id,
            dependency_hash=h,
            expires_at=now() + timedelta(minutes=5),
        )
    )
    return {
        "preview_token": id,
        **counts,
        "warning": "永久删除，没有回收站",
    }


def delete_confirm(tx, cmd):
    p = (
        tx.conn.execute(
            select(previews).where(
                previews.c.id == cmd.preview_token,
                previews.c.library_id == tx.lid,
                previews.c.epoch == tx.epoch,
            )
        )
        .mappings()
        .first()
    )
    require(p and p["target_type"] in {"note", "folder", "trash_note", "trash_folder"} and p["expires_at"] > now(), "TREE_CHANGED", "删除预览已过期")
    from .lifecycle import availability, impact
    fs, ns, _ = dependencies(tx, p["target_type"], p["target_id"])
    h, _ = impact(tx, p["target_type"], p["target_id"])
    require(h == p["dependency_hash"], "TREE_CHANGED", "内容或附件已改变，请重新预览")
    with availability(tx, ns, False):
        tx.conn.execute(update(notes).where(notes.c.id.in_(ns)).values(state="deleting"))
        if fs:
            tx.conn.execute(update(folders).where(folders.c.id.in_(fs)).values(state="deleting"))
        for id in ns:
            for hook in delete_hooks:
                hook(tx, id)
            tx.change("note", id, 0, "delete")
    tx.bump_tree()
    jid = enqueue(tx, "delete", {"notes": ns, "folders": fs}, "delete:" + cmd.operation_id)
    return {"deletion_job_id": jid, "state": "deleting"}


def cleanup(db, job):
    from app.modules.captures.schema import capture_entries, period_bindings, inline_todos

    def action(tx):
        # 逻辑删除时已经通知，清理不得重复推进任务，也不能重建已解绑的边。
        for id in job["payload_json"]["notes"]:
            require(tx.conn.scalar(select(notes.c.id).where(
                notes.c.library_id == tx.lid, notes.c.id == id, notes.c.state == "deleting"
            )), "NOTE_CHANGED", "Recheck the deletion job")
            # 永久清理只解除此日记的投影。原速记和附件按捕捉 ID 独立保留。
            for table in (capture_entries, period_bindings):
                tx.conn.execute(delete(table).where(table.c.library_id == tx.lid, table.c.note_id == id))
            tx.conn.execute(delete(inline_todos).where(
                inline_todos.c.library_id == tx.lid, inline_todos.c.source_type == "note",
                inline_todos.c.source_id == id))
            tx.conn.execute(delete(versions).where(versions.c.note_id == id))
            tx.conn.execute(delete(note_tags).where(note_tags.c.note_id == id))
            tx.conn.execute(delete(notes).where(notes.c.id == id))
            tx.conn.execute(
                tombstones.insert().values(
                    library_id=tx.lid,
                    epoch=tx.epoch,
                    entity_type="note",
                    entity_id=id,
                    delete_seq=tx.head["last_change_seq"],
                    deleted_at=now(),
                )
            )
        fs = job["payload_json"]["folders"]
        if fs:
            tx.conn.execute(delete(closure).where(closure.c.descendant_id.in_(fs)))
            tx.conn.execute(delete(folders).where(folders.c.id.in_(fs)))
        return {"content_deleted": True}

    publish(db, job, action)


handlers["delete"] = cleanup
