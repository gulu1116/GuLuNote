from app import __version__
from app.worker.registry import handlers
from app.platform.files import durable_replace
import re
import posixpath
import os
from urllib.parse import quote
from pathlib import PurePosixPath
from sqlalchemy import select, update, delete
from app.core.types import uid, now
from app.core.errors import require
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.modules.catalog.schema import closure
from app.modules.catalog.service import path, folder
from app.modules.assets.schema import assets, refs
from app.worker.queue import enqueue, publish
from .schema import transfers
from .archive import pack
from .links import rewrite


def find(conn, library, id, *columns):
    return conn.execute(select(*(columns or (transfers,))).where(
        transfers.c.id == id, transfers.c.library_id == library["id"],
        transfers.c.epoch == library["epoch"],
    )).mappings().first()


def create_export(tx, cmd, db=None):
    ids = set(cmd.target_ids)
    project = None
    if cmd.kind == "project_zip":
        from .project_package import snapshot

        require(len(ids) == 1, "INVALID_INPUT", "请选择一个项目", 422)
        project = snapshot(db, tx, next(iter(ids)))
        ids = set(project["notes"])
    base_depth = 0
    if cmd.kind == "folder_zip":
        for fid in ids:
            folder(tx.conn, tx.lid, fid)
        if len(ids) == 1:
            base_depth = len(path(tx.conn, tx.lid, next(iter(ids))))
        fids = select(closure.c.descendant_id).where(
            closure.c.library_id == tx.lid, closure.c.ancestor_id.in_(ids)
        )
        ids = set(
            tx.conn.execute(
                select(nt.c.id).where(
                    nt.c.folder_id.in_(fids), nt.c.library_id == tx.lid, nt.c.state == "active"
                )
            ).scalars()
        )
    require(ids or project, "INVALID_INPUT", "没有可导出的笔记", 422)
    from app.modules.captures.diary import export_markdown

    snapshots = []
    for id in sorted(ids):
        n = notes.get(tx.conn, tx.lid, id)
        snapshots.append(
            {
                **notes.public(n),
                "markdown": export_markdown(tx.conn, tx.lid, id, n["markdown"]),
                "path": [f["name"] for f in path(tx.conn, tx.lid, n["folder_id"])][base_depth:]
                if cmd.kind == "folder_zip"
                else [],
            }
        )
    tid = uid()
    aa = [
        dict(a)
        for a in tx.conn.execute(
            select(assets).where(
                assets.c.library_id == tx.lid,
                assets.c.owner_note_id.in_(ids),
                assets.c.state == "ready",
            )
        ).mappings()
    ]
    for a in aa:
        a["created_at"] = notes.iso(a["created_at"])
        tx.conn.execute(refs.insert().values(asset_id=a["id"], ref_kind="export", ref_owner_id=tid))
    jid = enqueue(tx, "export", {"transfer_id": tid}, "export:" + cmd.operation_id)
    tx.conn.execute(
        transfers.insert().values(
            id=tid,
            library_id=tx.lid,
            epoch=tx.epoch,
            kind=cmd.kind,
            state="pending",
            payload_json={
                "project": project,
                "notes": snapshots,
                "assets": aa,
                "include_assets": cmd.include_assets,
            },
            job_id=jid,
            created_at=now(),
        )
    )
    return {"transfer_id": tid, "job_id": jid}


def release_pins(tx, tid):
    ids = list(
        tx.conn.execute(
            select(refs.c.asset_id).where(refs.c.ref_kind == "export", refs.c.ref_owner_id == tid)
        ).scalars()
    )
    tx.conn.execute(delete(refs).where(refs.c.ref_kind == "export", refs.c.ref_owner_id == tid))
    for aid in ids:
        a = tx.conn.execute(select(assets).where(assets.c.id == aid)).mappings().first()
        if (
            a
            and a["state"] == "delete_pending"
            and not tx.conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid).limit(1))
        ):
            enqueue(tx, "asset_delete", {"asset_id": aid}, "asset_delete:" + aid)


def check_notes(conn, lid, snapshots):
    for note in snapshots:
        notes.get(conn, lid, note["id"])


def export(db, job):
    tid = job["payload_json"]["transfer_id"]
    with db.engine.connect() as c:
        t = dict(c.execute(select(transfers).where(transfers.c.id == tid)).mappings().one())
        schema = c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
        aa = t["payload_json"].get("assets")
        if aa is None:
            aa = [
                dict(a)
                for a in c.execute(
                    select(assets).where(
                        assets.c.owner_note_id.in_([n["id"] for n in t["payload_json"]["notes"]]),
                        assets.c.state == "ready",
                    )
                ).mappings()
            ]

    def safe(s):
        value = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", s)[:100].rstrip(" .") or "未命名"
        if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\..*)?", value):
            value = "_" + value
        return value

    mapping = {
        n["id"]: posixpath.join(
            "notes", *(safe(p) for p in n["path"]), safe(n["title"]) + "__" + n["id"][:8] + ".md"
        )
        for n in t["payload_json"]["notes"]
    }
    files = {}
    objects = []
    assetmap = {a["id"]: "assets/" + a["id"] + "/" + safe(a["original_name"]) for a in aa}
    if t["payload_json"]["include_assets"]:
        for a in aa:
            content = (db.asset_root / a["storage_key"]).read_bytes()
            from .archive import sha

            require(sha(content) == a["sha256"], "FILE_CORRUPT", "附件完整性校验失败", 422)
            files[assetmap[a["id"]]] = content
    for n in t["payload_json"]["notes"]:
        output = mapping[n["id"]]
        body = n["markdown"]
        replacements = {}
        for aid, target in assetmap.items():
            replacement = (
                quote(posixpath.relpath(target, str(PurePosixPath(output).parent)), safe="/")
                if target in files
                else "#asset-not-included"
            )
            replacements["asset:" + aid] = replacement
        for nid, target in mapping.items():
            replacements["note:" + nid] = quote(
                posixpath.relpath(target, str(PurePosixPath(output).parent)), safe="/"
            )
        body = rewrite(body, replacements)
        files[output] = body.encode()
        objects.append(
            {"source_id": n["id"], "path": output, "title": n["title"], "folder": n["path"]}
        )
    if project := t["payload_json"].get("project"):
        from app.core.types import canonical

        files["project.json"] = canonical(project).encode()
    key = tid + (".pdf" if t["kind"] == "note_pdf" else ".zip")
    out = (
        db.config.root
        / "exports"
        / (
            tid
            + "-"
            + job["lease_token"]
            + ".staging"
            + (".pdf" if t["kind"] == "note_pdf" else ".zip")
        )
    )
    if t["kind"] == "note_pdf":
        render_pdf(tid, out)
    else:
        pack(
            out,
            files,
            {
                "format": "gulunote-export",
                "app_version": __version__,
                "schema_revision": schema,
                "notes": objects,
                **({"project": "project.json"} if t["payload_json"].get("project") else {}),
            },
        )

    def finish(tx):
        check_notes(tx.conn, tx.lid, t["payload_json"]["notes"])
        durable_replace(out, db.config.root / "exports" / key)
        tx.conn.execute(
            update(transfers).where(transfers.c.id == tid).values(state="succeeded", result_key=key)
        )
        release_pins(tx, tid)
        return {"transfer_id": tid}

    try:
        publish(db, job, finish)
    except Exception:
        out.unlink(missing_ok=True)
        raise


handlers["export"] = export


def render_pdf(tid, out):
    from playwright.sync_api import sync_playwright
    from urllib.parse import urlparse

    origin = os.environ.get("GULUNOTE_RENDER_ORIGIN", "http://127.0.0.1:8000")
    require(
        urlparse(origin).hostname in {"127.0.0.1", "localhost"},
        "INVALID_INPUT",
        "PDF渲染只允许本机服务",
        422,
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            **({"channel": "chromium"} if os.name == "nt" else {"args": ["--no-sandbox"]}),
        )
        page = browser.new_page()
        page.route(
            "**/*",
            lambda route: route.continue_()
            if route.request.url.startswith(origin + "/") or route.request.url.startswith("data:")
            else route.abort(),
        )
        try:
            page.goto(origin + "/print/transfer/" + tid)
            page.locator("[data-print-ready]").first.wait_for(timeout=60000)
            page.evaluate("document.fonts.ready")
            page.wait_for_function(
                "Array.from(document.querySelectorAll('.diagram')).every(e=>e.querySelector('svg'))",
                timeout=30000,
            )
            page.evaluate(
                "Promise.all(Array.from(document.images).map(i=>i.decode().catch(()=>null)))"
            )
            page.pdf(
                path=str(out.with_suffix(".tmp")),
                format="A4",
                print_background=True,
                margin={"top": "15mm", "bottom": "15mm", "left": "12mm", "right": "12mm"},
            )
            with open(out.with_suffix(".tmp"), "rb+") as f:
                os.fsync(f.fileno())
            durable_replace(out.with_suffix(".tmp"), out)
        finally:
            browser.close()
