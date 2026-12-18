"""Portable export import with deterministic IDs fixed in a persisted preview."""

from app.modules.captures.diary import import_markdown
import base64
import posixpath
import hashlib
import io
import mimetypes
from urllib.parse import unquote, urlsplit
from pathlib import PurePosixPath
from sqlalchemy import select, update
from app.core.types import uid, now, content_hash, name_parts
from app.core.errors import require
from app.infrastructure.runtime_gate import durable_write
from app.modules.notes import service as notes
from app.modules.notes.routes import New
from app.modules.notes.schema import notes as nt
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import folders, sections
from app.modules.assets.schema import assets, refs
from .schema import transfers
from .archive import unpack, verify
from .links import rewrite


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
        catalog.folder(tx.conn, tx.lid, cmd.target_folder_id)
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
        "hash": hashlib.sha256(data).hexdigest(),
        "notes": plan,
        "target_folder_id": cmd.target_folder_id,
        "tree_revision": str(tx.head["tree_revision"]),
        "token": uid(),
        "asset_ids": {},
    }
    additional = {}
    if project:
        import json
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
    from markdown_it import MarkdownIt

    for n in plan:
        ids = {}
        for tok in MarkdownIt().parse(n["markdown"]):
            for child in tok.children or []:
                if child.type not in {"link_open", "image"}:
                    continue
                url = child.attrGet("src") or child.attrGet("href") or ""
                parsed = urlsplit(url)
                if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                    continue
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(n["path"]), unquote(parsed.path))
                )
                require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
                if target in files and target not in paths:
                    ids.setdefault(target, uid())
        payload["asset_ids"][n["id"]] = ids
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
    t = (
        tx.conn.execute(
            select(transfers).where(
                transfers.c.id == id,
                transfers.c.library_id == tx.lid,
                transfers.c.epoch == tx.epoch,
            )
        )
        .mappings()
        .first()
    )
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
        hashlib.sha256(source.read_bytes()).hexdigest() == p["hash"],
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
    root = p["target_folder_id"] or tx.conn.scalar(
        select(sections.c.root_folder_id).where(
            sections.c.library_id == tx.lid, sections.c.code == "inbox"
        )
    )
    catalog.folder(tx.conn, tx.lid, root)
    mapping = {n["path"]: n["id"] for n in p["notes"]}
    made = []
    skipped = []
    planned = []
    for n in p["notes"]:
        parent = root
        for name in n["folder"]:
            display, key, h = name_parts(name)
            existing = tx.conn.scalar(
                select(folders.c.id).where(
                    folders.c.parent_id == parent,
                    folders.c.name_key_hash == h,
                    folders.c.library_id == tx.lid,
                    folders.c.state == "active",
                )
            )
            parent = existing or catalog.create(tx, parent, name)["id"]
        exists = tx.conn.scalar(
            select(nt.c.id)
            .where(
                nt.c.folder_id == parent,
                nt.c.title == n["title"],
                nt.c.library_id == tx.lid,
                nt.c.state == "active",
            )
            .order_by(nt.c.id)
            .limit(1)
        )
        if exists and cmd.conflict_policy == "skip":
            skipped.append(n["path"])
            mapping[n["path"]] = exists
        else:
            planned.append((n, parent, exists))
    for n, parent, exists in planned:
        title = n["title"][:508] + "（导入）" if exists else n["title"]
        notes.create(
            tx,
            New(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                folder_id=parent,
                title=title,
                markdown="",
            ),
            id=n["id"],
        )
        body = import_markdown(tx.conn, tx.lid, n["markdown"])
        from markdown_it import MarkdownIt

        urls = set()
        for tok in MarkdownIt().parse(body):
            for child in tok.children or []:
                if child.type in {"image", "link_open"}:
                    url = child.attrGet("src") or child.attrGet("href")
                    urls.add(url)
        for url in urls:
            parsed = urlsplit(url)
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            target = posixpath.normpath(
                posixpath.join(posixpath.dirname(n["path"]), unquote(parsed.path))
            )
            require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
            replacement = None
            if target in mapping:
                replacement = "note:" + mapping[target]
            elif target in files:
                aid = p.get("asset_ids", {}).get(n["id"], {}).get(target) or uid()
                if not tx.conn.scalar(select(assets.c.id).where(assets.c.id == aid)):
                    key = aid + "/original"
                    dest = db.asset_root / key
                    durable_write(dest, files[target])
                    tx.conn.execute(
                        assets.insert().values(
                            id=aid,
                            library_id=tx.lid,
                            owner_note_id=n["id"],
                            storage_key=key,
                            original_name=PurePosixPath(target).name,
                            mime=mimetypes.guess_type(target)[0] or "application/octet-stream",
                            bytes=len(files[target]),
                            sha256=hashlib.sha256(files[target]).hexdigest(),
                            state="ready",
                            thumbnail_status="unsupported",
                            created_at=now(),
                        )
                    )
                    tx.conn.execute(
                        refs.insert().values(
                            asset_id=aid, ref_kind="explicit", ref_owner_id=n["id"]
                        )
                    )
                replacement = "asset:" + aid
            if replacement:
                body = rewrite(body, {url: replacement})
        current = notes.get(tx.conn, tx.lid, n["id"])
        current.update(markdown=body, content_hash=content_hash(title, body))
        for hook in notes.save_hooks:
            hook(tx, current)
        tx.conn.execute(
            update(nt)
            .where(nt.c.id == n["id"])
            .values(markdown=body, content_hash=current["content_hash"])
        )
        made.append(n["id"])
    tx.conn.execute(update(transfers).where(transfers.c.id == id).values(state="succeeded"))
    result = {"imported": made, "skipped": skipped}
    if mode == "copy":
        result["project_id"] = project_package.apply(
            db, tx, p["project"], dict(zip(p["sources"], made, strict=True)), mode
        )
    return result


def recover_imports(db):
    """Compensate uncommitted deterministic files while the instance lock is held."""
    db.gate.check()
    if db.gate.original.get("cutover"):
        return
    with db.engine.connect() as c:
        lib = db.identity(c)
        rows = list(
            c.execute(
                select(transfers).where(
                    transfers.c.kind == "import",
                    transfers.c.library_id == lib["id"],
                    transfers.c.epoch == lib["epoch"],
                )
            ).mappings()
        )
        known = {r["payload_json"]["file"] for r in rows}
        for row in rows:
            if row["state"] != "preview":
                continue
            for ids in row["payload_json"].get("asset_ids", {}).values():
                for aid in ids.values():
                    if not c.scalar(select(assets.c.id).where(assets.c.id == aid)):
                        (db.asset_root / aid / "original").unlink(missing_ok=True)
    import time

    for file in (db.config.root / "staging").glob("import-*.zip"):
        if file.name not in known and time.time() - file.stat().st_mtime > 86400:
            file.unlink()
