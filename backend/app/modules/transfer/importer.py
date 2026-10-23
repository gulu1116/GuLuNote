"""Portable export import with deterministic IDs fixed in a persisted preview."""

import base64
import posixpath
import hashlib
from pathlib import PurePosixPath
from sqlalchemy import select, update
from app.core.types import uid, now, content_hash
from app.core.errors import require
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
    file = db.config.root / "staging" / (id + ".zip")
    file.write_bytes(data)
    files = unpack(file)
    manifest = verify(files, "gulunote-export")
    plan = []
    for n in manifest["notes"]:
        require(
            n["path"] in files and n["path"].endswith(".md"), "INVALID_ARCHIVE", "缺少笔记文件", 422
        )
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
    }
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
    root = p["target_folder_id"] or tx.conn.scalar(
        select(sections.c.root_folder_id).where(
            sections.c.library_id == tx.lid, sections.c.code == "inbox"
        )
    )
    catalog.folder(tx.conn, tx.lid, root)
    mapping = {n["path"]: n["id"] for n in p["notes"]}
    made = []
    skipped = []
    for n in p["notes"]:
        parent = root
        for name in n["folder"]:
            from app.core.types import name_parts

            display, key, h = name_parts(name)
            existing = tx.conn.scalar(
                select(folders.c.id).where(
                    folders.c.parent_id == parent, folders.c.name_key_hash == h
                )
            )
            parent = existing or catalog.create(tx, parent, name)["id"]
        exists = tx.conn.scalar(
            select(nt.c.id).where(nt.c.folder_id == parent, nt.c.title == n["title"])
        )
        if exists and cmd.conflict_policy == "skip":
            skipped.append(n["path"])
            continue
        title = n["title"] + "（导入）" if exists else n["title"]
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
        body = n["markdown"]
        from markdown_it import MarkdownIt

        urls = set()
        for tok in MarkdownIt().parse(body):
            for child in tok.children or []:
                if child.type in {"image", "link_open"}:
                    url = child.attrGet("src") or child.attrGet("href")
                    urls.add(url)
        for url in urls:
            if ":" in url or url.startswith(("#", "/")):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(n["path"]), url))
            require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
            replacement = None
            if target in mapping:
                replacement = "note:" + mapping[target]
            elif target in files:
                aid = uid()
                key = aid + "/original"
                dest = db.asset_root / key
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(files[target])
                tx.conn.execute(
                    assets.insert().values(
                        id=aid,
                        library_id=tx.lid,
                        owner_note_id=n["id"],
                        storage_key=key,
                        original_name=PurePosixPath(target).name,
                        mime="application/octet-stream",
                        bytes=len(files[target]),
                        sha256=hashlib.sha256(files[target]).hexdigest(),
                        state="ready",
                        thumbnail_status="unsupported",
                        created_at=now(),
                    )
                )
                tx.conn.execute(
                    refs.insert().values(asset_id=aid, ref_kind="explicit", ref_owner_id=n["id"])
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
    return {"imported": made, "skipped": skipped}
