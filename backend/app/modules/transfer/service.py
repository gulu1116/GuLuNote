import stat
from collections import defaultdict
from itertools import batched

from app import __version__
from app.platform.files import durable_replace
import re
import posixpath
import os
from sqlalchemy import func, select, update, delete
from app.core.types import uid, now, iso
from app.core.errors import require
from app.infrastructure.db import library_row, library_rows
from app.infrastructure.schema import alembic_version, id_key, row_dicts
from app.modules.notes import read as notes
from app.modules.notes.schema import notes as nt
from app.modules.catalog.schema import closure
from app.modules.catalog.queries import paths_for, visible_folders
from app.modules.assets.references import add_refs
from app.modules.assets.schema import assets, refs
from app.modules.assets.jobs import enqueue_assets
from app.worker.jobs import enqueue, publish
from .schema import transfers
from .archive import check_original, pack
from .links import rewrite


def find(conn, library, id, *columns):
    return library_row(
        conn, library["id"], transfers, id, transfers.c.epoch == library["epoch"], columns=columns
    )


_payload = transfers.c.payload_json
_DOWNLOAD = (
    transfers.c.state, transfers.c.kind, transfers.c.result_key,
    func.json_extract(_payload, "$.notes[*].id", type_=_payload.type).label("ids"),
    func.json_length(_payload, "$.notes").label("count"),
    func.json_type(_payload["notes"]).label("shape"),
)


def download_file(db, id):
    unavailable = "TRANSFER_NOT_READY", "文件未就绪", 409
    with db.read_library() as (conn, lib):
        result = find(conn, lib, id, *_DOWNLOAD)
        require(result and result["state"] == "succeeded", *unavailable)
        # JSON_EXTRACT omits missing IDs. Never authorize a partial snapshot.
        ids = result["ids"] or []
        require(result["shape"] == "ARRAY" and len(ids) == result["count"]
                and (ids or result["kind"] == "project_zip"), *unavailable)
        notes.require_notes(conn, lib["id"], *ids)
    # A completed import has no output. Export files can also disappear after completion.
    require(result["result_key"], *unavailable)
    path = db.config.root / "exports" / result["result_key"]
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        info = None
    require(info and stat.S_ISREG(info.st_mode), *unavailable)
    return result["kind"], path, info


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
        visible_folders(tx.conn, tx.lid, ids)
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
    from app.modules.captures.diary import expand_diaries

    snapshots = [notes.public(n) for n in notes.get_many(tx.conn, tx.lid, sorted(ids))]
    paths = paths_for(tx.conn, tx.lid, (n["folder_id"] for n in snapshots)) if cmd.kind == "folder_zip" else {}
    for note in snapshots:
        note["path"] = [f["name"] for f in paths.get(note["folder_id"], ())[base_depth:]]
    expand_diaries(tx.conn, tx.lid, snapshots)
    tid = uid()
    originals = library_rows(
        tx.conn, tx.lid, assets, assets.c.owner_note_id.in_(ids), assets.c.state == "ready",
    )
    for asset in originals:
        asset["created_at"] = iso(asset["created_at"])
    add_refs(tx, "export", tid, (a["id"] for a in originals))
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
                "assets": originals,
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
    include = originals and payload["include_assets"]
    for asset in originals:
        target = "#asset-not-included"
        if include:
            target = "assets/" + asset["id"] + "/" + safe(asset["original_name"])
        targets["asset:" + asset["id"]] = target

    def sources():
        for asset in originals:
            yield targets["asset:" + asset["id"]], db.asset_root / asset["storage_key"], asset["sha256"]

    files = {}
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
    pack(out, files, manifest, originals=sources() if include else ())


def export(db, job):
    tid = job["payload_json"]["transfer_id"]
    with db.engine.connect() as c:
        t = transfers.c
        kind, payload = c.execute(select(t.kind, t.payload_json).where(t.id == tid)).one()
        pdf = kind == "note_pdf"
        schema = None if pdf else c.scalar(alembic_version.select())
        originals = payload.get("assets")
        if originals is None:
            query = select(assets).where(
                assets.c.owner_note_id.in_([n["id"] for n in payload["notes"]]),
                assets.c.state == "ready",
            )
            originals = list(row_dicts(c.execute(query)))

    suffix = ".pdf" if pdf else ".zip"
    key = tid + suffix
    out = db.config.root / "exports" / (tid + "-" + job["lease_token"] + ".staging" + suffix)
    if pdf:
        if payload["include_assets"]:
            for asset in originals:
                with (db.asset_root / asset["storage_key"]).open("rb") as stream:
                    check_original(stream, asset["sha256"])
        render_pdf(tid, out)
    else:
        write_archive(db, out, payload, originals, schema)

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
