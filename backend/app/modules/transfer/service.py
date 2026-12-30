from collections import defaultdict
from itertools import batched

from app import __version__
from app.platform.files import durable_replace, file_sha256
import re
import posixpath
import os
from sqlalchemy import select, update, delete
from app.core.types import uid, now
from app.core.errors import require
from app.infrastructure.schema import id_key
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.modules.catalog.schema import closure
from app.modules.catalog.service import paths_for, folder
from app.modules.assets.schema import assets, refs
from app.modules.assets.jobs import enqueue_assets
from app.worker.jobs import enqueue, publish
from .schema import transfers
from .archive import pack, sha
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
            fid = next(iter(ids))
            base_depth = len(paths_for(tx.conn, tx.lid, ids)[fid])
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

    rows = notes.get_many(tx.conn, tx.lid, sorted(ids))
    paths = paths_for(tx.conn, tx.lid, (n["folder_id"] for n in rows)) if cmd.kind == "folder_zip" else {}
    snapshots = [
        {
            **notes.public(n),
            "markdown": export_markdown(tx.conn, tx.lid, n["id"], n["markdown"]),
            "path": [f["name"] for f in paths.get(n["folder_id"], ())[base_depth:]],
        }
        for n in rows
    ]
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
    if aa:
        tx.conn.execute(refs.insert(), [
            dict(asset_id=a["id"], ref_kind="export", ref_owner_id=tid) for a in aa
        ])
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


def _release_pins(tx, ids):
    pins = (refs.c.ref_kind == "export") & refs.c.ref_owner_id.in_(ids)
    waiting = select(refs.c.asset_id, refs.c.ref_owner_id).join(
        assets, assets.c.id == refs.c.asset_id
    ).where(pins, assets.c.state == "delete_pending")
    # A shared original becomes eligible at the last export that held it.
    last = {}
    positions = {id_key(tid): i for i, tid in enumerate(ids)}
    with tx.conn.execute(waiting.execution_options(yield_per=512)) as rows:
        for aid, tid in rows:
            last[aid] = max(positions[tid], last.get(aid, 0))
    tx.conn.execute(delete(refs).where(pins))
    for batch in batched(sorted(last, key=last.get), 512):
        held = set(tx.conn.scalars(select(refs.c.asset_id).distinct().where(refs.c.asset_id.in_(batch))))
        enqueue_assets(tx, "asset_delete", ({"asset_id": aid} for aid in batch if aid not in held))


def settle_exports(tx, outcomes):
    for batch in batched(outcomes, 512):
        _release_pins(tx, [tid for tid, _ in batch])
        grouped = defaultdict(list)
        for tid, state in batch:
            grouped[state].append(tid)
        for state, ids in grouped.items():
            tx.conn.execute(update(transfers).where(transfers.c.id.in_(ids)).values(state=state))


def check_notes(conn, lid, snapshots):
    notes.require_notes(conn, lid, *(n["id"] for n in snapshots))


def write_archive(db, out, payload, originals, schema):
    def safe(s):
        value = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", s)[:100].rstrip(" .") or "未命名"
        if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\..*)?", value):
            value = "_" + value
        return value

    targets = {
        "note:" + n["id"]: posixpath.join(
            "notes", *(safe(p) for p in n["path"]), safe(n["title"]) + "__" + n["id"][:8] + ".md"
        )
        for n in payload["notes"]
    }
    files = {}
    for asset in originals:
        target = "#asset-not-included"
        if payload["include_assets"]:
            target = "assets/" + asset["id"] + "/" + safe(asset["original_name"])
            content = (db.asset_root / asset["storage_key"]).read_bytes()
            require(sha(content) == asset["sha256"], "FILE_CORRUPT", "附件完整性校验失败", 422)
            files[target] = content
        targets["asset:" + asset["id"]] = target
    objects = []
    for n in payload["notes"]:
        output = targets["note:" + n["id"]]
        files[output] = rewrite(n["markdown"], targets, relative_to=posixpath.dirname(output)).encode()
        objects.append({"source_id": n["id"], "path": output, "title": n["title"], "folder": n["path"]})
    manifest = dict(format="gulunote-export", app_version=__version__, schema_revision=schema, notes=objects)
    if project := payload.get("project"):
        from app.core.types import canonical

        files["project.json"] = canonical(project).encode()
        manifest["project"] = "project.json"
    pack(out, files, manifest)


def export(db, job):
    tid = job["payload_json"]["transfer_id"]
    with db.engine.connect() as c:
        t = dict(c.execute(select(transfers).where(transfers.c.id == tid)).mappings().one())
        pdf = t["kind"] == "note_pdf"
        payload = t["payload_json"]
        schema = None if pdf else c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
        aa = payload.get("assets")
        if aa is None:
            aa = [
                dict(a)
                for a in c.execute(
                    select(assets).where(
                        assets.c.owner_note_id.in_([n["id"] for n in payload["notes"]]),
                        assets.c.state == "ready",
                    )
                ).mappings()
            ]

    suffix = ".pdf" if pdf else ".zip"
    key = tid + suffix
    out = db.config.root / "exports" / (tid + "-" + job["lease_token"] + ".staging" + suffix)
    if pdf:
        if payload["include_assets"]:
            for asset in aa:
                require(file_sha256(db.asset_root / asset["storage_key"]) == asset["sha256"],
                        "FILE_CORRUPT", "附件完整性校验失败", 422)
        render_pdf(tid, out)
    else:
        write_archive(db, out, payload, aa, schema)

    def finish(tx, _permissions):
        check_notes(tx.conn, tx.lid, payload["notes"])
        durable_replace(out, db.config.root / "exports" / key)
        tx.conn.execute(
            update(transfers).where(transfers.c.id == tid).values(state="succeeded", result_key=key)
        )
        _release_pins(tx, [tid])
        return {"transfer_id": tid}

    try:
        publish(db, job, finish)
    except Exception:
        out.unlink(missing_ok=True)
        raise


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
