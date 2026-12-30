"""Portable export import with deterministic IDs fixed in a persisted preview."""

from app.platform.files import file_sha256
from app.modules.captures.diary import import_markdown
import base64
import io
import json
import mimetypes
from itertools import batched
from pathlib import PurePosixPath
from sqlalchemy import case, func, select, tuple_, update
from app.core.types import uid, now, name_parts
from app.core.errors import require
from app.infrastructure.runtime_gate import durable_write
from app.infrastructure.schema import id_key
from app.modules.notes import service as notes
from app.modules.notes.commands import NoteDraft
from app.modules.notes.schema import notes as nt
from app.modules.catalog import service as catalog
from app.modules.catalog.queries import folder
from app.modules.assets.originals import original_key
from app.modules.assets.references import add_refs
from app.modules.assets.schema import assets
from .schema import transfers
from .service import find
from .archive import sha, unpack, verify
from .links import local_links, rewrite


def _existing(tx, keys):
    # Decide every conflict before writing. Use the lowest ID among existing peers.
    result = {}
    for batch in batched(dict.fromkeys(keys), 500):
        rows = tx.conn.execute(
            select(nt.c.folder_id, nt.c.title, func.min(nt.c.id))
            .where(nt.c.library_id == tx.lid, nt.c.state == "active",
                   tuple_(nt.c.folder_id, nt.c.title).in_(batch))
            .group_by(nt.c.folder_id, nt.c.title)
        )
        result.update({(fid, title): id for fid, title, id in rows})
    return [result.get((id_key(fid), title)) for fid, title in keys]


def _title(title, existing):
    return title[:508] + "（导入）" if existing else title


def markdown(tx, cmd):
    targets = catalog.NoteDestinations(tx)
    [exists] = _existing(tx, [(cmd.target_folder_id or targets.inbox, cmd.title)])
    if exists and cmd.conflict_policy == "skip":
        return {"skipped": True}
    draft = NoteDraft(
        folder_id=cmd.target_folder_id, title=_title(cmd.title, exists),
        markdown=import_markdown(tx.conn, tx.lid, cmd.markdown.removeprefix("\ufeff")),
    )
    return notes.create(tx, draft, destinations=targets)


def prepare(db, tx, cmd):
    try:
        data = base64.b64decode(cmd.archive_base64, validate=True)
    except ValueError:
        require(False, "INVALID_ARCHIVE", "编码无效", 422)
    require(
        len(data) <= 64 * 1024 * 1024, "INVALID_ARCHIVE", "当前导入接口最多64MiB，请拆分导入", 413
    )
    id = uid()
    file = db.config.root / "staging" / ("import-" + id + ".zip")
    files = unpack(io.BytesIO(data), max_bytes=256 * 1024 * 1024)
    manifest = verify(files, "gulunote-export")
    entries = manifest.get("notes")
    project = manifest.get("project") == "project.json"
    require(
        isinstance(entries, list) and (entries or project) and len(entries) <= 10000,
        "INVALID_ARCHIVE",
        "笔记清单无效",
        422,
    )
    if cmd.target_folder_id:
        folder(tx.conn, tx.lid, cmd.target_folder_id)
    plan = []
    paths = set()
    for n in entries:
        require(
            isinstance(n, dict)
            and isinstance(n.get("path"), str)
            and isinstance(n.get("title"), str)
            and len(n["title"]) <= 512
            and isinstance(n.get("folder", []), list),
            "INVALID_ARCHIVE",
            "笔记条目无效",
            422,
        )
        require(
            n["path"] in files and n["path"].endswith(".md") and n["path"] not in paths,
            "INVALID_ARCHIVE",
            "笔记文件缺失或重复",
            422,
        )
        paths.add(n["path"])
        for part in n.get("folder", []):
            require(isinstance(part, str), "INVALID_ARCHIVE", "目录名称无效", 422)
            name_parts(part)
        try:
            body = files[n["path"]].decode("utf-8-sig")
        except UnicodeError:
            require(False, "INVALID_ARCHIVE", "Markdown必须使用UTF-8", 422)
        plan.append(
            {
                "id": uid(),
                "title": n["title"],
                "path": n["path"],
                "folder": n.get("folder", []),
                "markdown": body,
            }
        )
    payload = {
        "file": file.name,
        "hash": sha(data),
        "notes": plan,
        "target_folder_id": cmd.target_folder_id,
        "tree_revision": str(tx.head["tree_revision"]),
        "token": uid(),
        "asset_ids": {},
    }
    additional = {}
    if project:
        from .project_package import validate, can_update

        try:
            raw = json.loads(files["project.json"])
            ids = [n["source_id"] for n in entries]
            require(all(isinstance(n, str) for n in ids), "INVALID_ARCHIVE", "笔记标识无效", 422)
        except (KeyError, ValueError, RecursionError):
            require(False, "INVALID_ARCHIVE", "项目清单缺失或损坏", 422)
        bundle = validate(raw, ids)
        payload.update(project=bundle.model_dump(), sources=ids)
        additional["project"] = dict(
            title=bundle.title,
            tasks=len(bundle.tasks),
            can_update=can_update(db, tx, bundle),
            description=bundle.description,
            next_step=bundle.next_step,
        )
    for n in plan:
        targets = local_links(n["markdown"], n["path"])[0].values()
        payload["asset_ids"][n["id"]] = {
            target: uid() for target in dict.fromkeys(targets) if target in files and target not in paths
        }
    durable_write(file, data)
    tx.conn.execute(
        transfers.insert().values(
            id=id,
            library_id=tx.lid,
            epoch=tx.epoch,
            kind="import",
            state="preview",
            payload_json=payload,
            created_at=now(),
        )
    )
    return {
        **additional,
        "transfer_id": id,
        "preview_token": payload["token"],
        "notes": [{"title": n["title"], "path": n["path"]} for n in plan],
    }


def commit(db, tx, id, cmd):
    fields = transfers.c
    t = find(tx.conn, tx.library, id, fields.kind, fields.state, fields.payload_json)
    require(t and t["kind"] == "import", "NOT_FOUND", "导入预览不存在", 404)
    p = t["payload_json"]
    require(
        t["state"] == "preview"
        and p["token"] == cmd.preview_token
        and p["tree_revision"] == str(tx.head["tree_revision"]),
        "TREE_CHANGED",
        "导入预览已失效",
    )
    source = db.config.root / "staging" / p["file"]
    require(
        file_sha256(source) == p["hash"],
        "INVALID_ARCHIVE",
        "预览后输入发生改变",
        422,
    )
    files = unpack(source)
    from . import project_package

    mode = cmd.project_mode
    if mode != "notes":
        require(p.get("project"), "INVALID_ARCHIVE", "未找到项目清单", 422)
        if mode == "update":
            pid = project_package.apply(db, tx, p["project"], dict.fromkeys(p["sources"]), mode)
            tx.conn.execute(update(transfers).where(transfers.c.id == id).values(state="succeeded"))
            return {"imported": [], "skipped": [], "project_id": pid}
        require(cmd.conflict_policy == "rename", "INVALID_INPUT", "项目副本需独立导入笔记", 422)
    elif not p["notes"]:
        require(False, "INVALID_ARCHIVE", "此包没有笔记，请选择导入项目", 422)
    targets = catalog.NoteDestinations(tx)
    root = targets.resolve(p["target_folder_id"])
    entries = p["notes"]
    keys = [(targets.descend(root, n["folder"]), n["title"]) for n in entries]
    existing = _existing(tx, keys)
    mapping = {n["path"]: n["id"] for n in entries}
    made = []
    skipped = []
    planned = []
    for n, (parent, _), exists in zip(entries, keys, existing, strict=True):
        if exists and cmd.conflict_policy == "skip":
            skipped.append(n["path"])
            mapping[n["path"]] = exists
        else:
            planned.append((n, parent, _title(n["title"], exists)))
    for group in batched(planned, 256):
        ids = [n["id"] for n, _, _ in group]
        with notes.import_group(tx, ids):
            _create_notes(db, tx, group, targets, files, mapping, p.get("asset_ids", {}))
        made.extend(ids)
    tx.conn.execute(update(transfers).where(transfers.c.id == id).values(state="succeeded"))
    result = {"imported": made, "skipped": skipped}
    if mode == "copy":
        result["project_id"] = project_package.apply(
            db, tx, p["project"], dict(zip(p["sources"], made, strict=True)), mode
        )
    return result


def _stored_assets(conn, ids):
    return set(conn.scalars(select(assets.c.id).where(assets.c.id.in_(ids))))


def _write_originals(db, tx, nid, files, originals, digests):
    # Limit live SQL parameters while the Markdown parser still holds the document.
    for batch in batched(originals, 32):
        rows = []
        for aid, path in batch:
            key = original_key(aid)
            data = files[path]
            durable_write(db.asset_root / key, data)
            if path not in digests:
                digests[path] = sha(data)
            rows.append(dict(
                id=aid, library_id=tx.lid, owner_note_id=nid, storage_key=key,
                original_name=PurePosixPath(path).name, bytes=len(data), sha256=digests[path],
                mime=mimetypes.guess_type(path)[0] or "application/octet-stream",
                state="ready", thumbnail_status="unsupported", created_at=now(),
            ))
        tx.conn.execute(assets.insert(), rows)
        add_refs(tx, "explicit", nid, (aid for aid, _ in batch))


def _create_notes(db, tx, group, targets, files, mapping, asset_ids):
    # Under the head lock each reserved ID can be materialized at most once, even for URL aliases.
    reserved = (aid for n, _, _ in group for aid in asset_ids.get(n["id"], {}).values())
    stored = {aid for batch in batched(reserved, 512) for aid in _stored_assets(tx.conn, batch)}
    digests = {}
    for n, parent, title in group:
        planned = asset_ids.get(n["id"], {})
        originals = []
        body = import_markdown(tx.conn, tx.lid, n["markdown"])
        replacements = {}
        links, parsed = local_links(body, n["path"])
        for url, target in links.items():
            if target in mapping:
                replacements[url] = "note:" + mapping[target]
            elif target in files:
                aid = planned.get(target)
                if not aid:  # Older previews did not reserve original IDs.
                    aid = uid()
                    stored.update(_stored_assets(tx.conn, [aid]))
                key = id_key(aid)
                if key not in stored:
                    stored.add(key)
                    originals.append((aid, target))
                replacements[url] = "asset:" + aid
        _write_originals(db, tx, n["id"], files, originals, digests)
        body = rewrite(body, replacements, parsed=parsed)
        del parsed, links, replacements, originals
        # Materialize originals first so normal creation validates and indexes the final text once.
        notes.create(
            tx,
            NoteDraft(folder_id=parent, title=title, markdown=body),
            id=n["id"], destinations=targets,
        )


def recover_imports(db):
    """Compensate uncommitted deterministic files while the instance lock is held."""
    db.gate.check()
    if db.gate.original.get("cutover"):
        return
    with db.read_library() as (c, lib):
        t = transfers.c
        # The supervisor holds the instance lock. Don't read past note bodies or project packages.
        rows = c.execute(select(
            func.json_extract(t.payload_json, "$.file"),
            case((t.state == "preview", func.json_extract(t.payload_json, "$.asset_ids"))),
        ).where(t.kind == "import", t.library_id == lib["id"], t.epoch == lib["epoch"])).all()
        if any(name is None for name, _ in rows):
            raise KeyError("file")
        known = {json.loads(name) for name, _ in rows}
        pending = (
            aid for _, plan in rows if plan is not None
            for ids in json.loads(plan).values() for aid in ids.values()
        )
        for batch in batched(pending, 512):
            found = _stored_assets(c, batch)
            for aid in batch:
                if id_key(aid) not in found:
                    (db.asset_root / aid / "original").unlink(missing_ok=True)
    import time

    for file in (db.config.root / "staging").glob("import-*.zip"):
        if file.name not in known and time.time() - file.stat().st_mtime > 86400:
            file.unlink()
