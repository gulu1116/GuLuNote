"""Explicit local extraction and page-level evidence. Original attachments stay immutable."""

from app.platform.processes import runtime_command, limited_run

import json
import subprocess
from sqlalchemy import select, update
from fastapi import Request
from fastapi.responses import FileResponse
from app.core.types import Empty
from app.core.errors import require
from app.http import response, write_command
from app.infrastructure.uow import internal, locked_epoch
from app.worker import ACTIVE_JOBS
from app.infrastructure.schema import jobs
from app.modules.assets.schema import assets
from app.modules.catalog.queries import path, paths_for
from app.modules.notes import read as notes
from app.worker.jobs import enqueue, fenced, publish
from .schema import documents
from . import sources, retrieval


_OWNER = select(assets.c.id, assets.c.owner_note_id)
_STATUS = (
    _OWNER.add_columns(documents.c.state, jobs.c.state.label("job_state"))
    .outerjoin_from(assets, documents, documents.c.asset_id == assets.c.id)
    .outerjoin(jobs, jobs.c.id == documents.c.job_id)
)
_FILE = _OWNER.add_columns(assets.c.original_name, assets.c.sha256, assets.c.storage_key)


def owned_asset(tx, id, query=_FILE):
    row = sources.asset_rows(tx, [id], query)[id]
    sources.require_asset(row)
    notes.require_notes(tx.conn, tx.lid, row.owner_note_id)
    return row


def queue(tx, id, cmd):
    d = documents.c
    a = owned_asset(tx, id, _STATUS.add_columns(
        assets.c.original_name, assets.c.bytes, assets.c.sha256, d.sha256.label("cached"), d.job_id,
    ))
    require(
        a.original_name.lower().endswith(".pdf") and a.bytes <= 20 * 1024 * 1024,
        "PDF_INVALID",
        "请选择不超过 20 MB 的 PDF",
        422,
    )
    if a.cached == a.sha256 and (a.state == "ready" or a.job_state in ACTIVE_JOBS):
        return {"job_id": a.job_id, "state": a.state}
    jid = enqueue(
        tx,
        "pdf_extract",
        {"asset_id": id, "sha256": a.sha256},
        "pdf:" + cmd.operation_id,
        max_attempts=1,
    )
    # The locked lookup also tells us whether this is a retry of an existing document.
    write = update(documents).where(d.asset_id == id) if a.job_id is not None else documents.insert()
    tx.conn.execute(write.values(
        asset_id=id, library_id=tx.lid, sha256=a.sha256, state="queued", job_id=jid,
        pages_json=[], coverage_json={},
    ))
    return {"job_id": jid, "state": "queued"}


def run(db, job):
    id = job["payload_json"]["asset_id"]

    def checked_asset(tx):
        a = owned_asset(tx, id)
        require(a.sha256 == job["payload_json"]["sha256"], "SOURCES_CHANGED", "PDF 已变化")
        return a

    def prepare(tx):
        fenced(tx, job)
        return checked_asset(tx)

    a = internal(db, job["epoch"], prepare)
    try:
        proc = limited_run(
            runtime_command("pdf-extract", str(db.asset_root / a.storage_key)),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        result = json.loads(proc.stdout) if proc.returncode == 0 else {"error": "PDF_LIMIT"}
    except (subprocess.TimeoutExpired, ValueError):
        result = {"error": "PDF_LIMIT"}
    require(not result.get("error"), result.get("error", "PDF_INVALID"), "PDF 文字读取未完成", 422)
    require(result.get("sha256") == a.sha256, "SOURCES_CHANGED", "附件校验不一致")

    def finish(tx, _permissions):
        checked_asset(tx)
        tx.conn.execute(
            update(documents)
            .where(documents.c.asset_id == id, documents.c.job_id == job["id"])
            .values(state="ready", pages_json=result["pages"], coverage_json=result["coverage"])
        )
        return {"asset_id": id, **result["coverage"]}

    publish(db, job, finish)


def evidence(tx, scope, allowed, words, paths):
    ids = scope.get("pdf_asset_ids", [])
    require(sources.valid_ids(ids), "INVALID_INPUT", "每次最多选择 4 份 PDF", 422)
    pages = scope.get("pdf_pages", {})
    require(isinstance(pages, dict) and set(pages) == set(ids),
            "INVALID_INPUT", "请明确选择每份 PDF 的页码", 422)
    if not ids:
        return [], []
    c = assets.c
    attachments = sources.asset_rows(tx, ids, select(c.id, c.owner_note_id, c.original_name, c.sha256))
    d = documents.c
    query = select(d.sha256, d.pages_json, d.coverage_json).where(
        d.library_id == tx.lid, d.state == "ready"
    )
    if scope.get("kind") in {"selected_notes", "selected_objects"}:
        # Explicit owners passed get_many, including all ancestors, in this locked plan.
        folders = (allowed[a.owner_note_id]["folder_id"] for a in attachments.values()
                   if a and a.owner_note_id in allowed)
        paths.update(paths_for(tx.conn, tx.lid, folders))
    rows, coverage = [], []

    # Release each decoded document (up to 120,000 characters) before reading the next.
    def add(id):
        a = attachments[id]
        sources.require_asset(a)
        owner = allowed.get(a.owner_note_id)
        require(owner is not None, "AGENT_SCOPE_VIOLATION", "PDF 不在本次笔记范围内", 422)
        doc = tx.conn.execute(query.where(d.asset_id == a.id)).first()
        require(
            doc and doc.sha256 == a.sha256,
            "PDF_NOT_READY",
            "请先读取所选 PDF 的文字",
            422,
        )
        fid = owner["folder_id"]
        if fid not in paths:
            paths[fid] = path(tx.conn, tx.lid, fid)
        original_path = [f["name"] for f in paths[fid]]
        by_page = {p["page"]: p for p in doc.pages_json}
        selected = pages[id]
        require(isinstance(selected, list) and 0 < len(selected) <= 4 - len(rows)
                and all(type(i) is int and i in by_page for i in selected)
                and len(set(selected)) == len(selected),
                "INVALID_INPUT", "请选择可读取的页码，合计最多四页", 422)
        coverage.append(
            {"asset_id": id, "name": a.original_name, **doc.coverage_json, "selected_pages": selected.copy()}
        )
        for number in selected:
            text = by_page[number]["text"]
            rows.append(
                dict(
                    note_id=a.owner_note_id,
                    source_kind="pdf",
                    source_id=id,
                    source_revision=owner["revision"],
                    content_hash=a.sha256,
                    title=a.original_name + f" · 第 {number} 页",
                    path_json=[*original_path, owner["title"], "PDF"],
                    metadata_json={"partial": len(text) > 4000},
                    anchor=str(number),
                    state="active",
                    excerpt=retrieval.excerpt(text, words, 4000),
                )
            )

    for id in ids:
        add(id)
    return rows, coverage


def register(app):
    db = app.state.db

    def read_current(action):
        # Keep the epoch and maintenance checks without recording a library write.
        epoch = db.current_library()["epoch"]
        with locked_epoch(db, epoch) as tx:
            return action(tx)

    @app.post("/api/v1/assets/{id}/ai-text")
    def extract(id: str, cmd: Empty, request: Request):
        return write_command(request, cmd, lambda tx: queue(tx, id, cmd))

    @app.get("/api/v1/ai/documents")
    def listing(request: Request, asset_ids: str = ""):
        ids = asset_ids.split(",") if asset_ids else []
        require(len(ids) <= 50, "INVALID_INPUT", "一次最多查看 50 份 PDF", 422)

        def read(tx):
            if not ids:
                return {"items": []}
            query = _STATUS.add_columns(documents.c.coverage_json, jobs.c.last_error)
            found = sources.asset_rows(tx, ids, query)
            items, owners = [], []
            for id in ids:
                row = found[id]
                if row is None:
                    break
                owners.append(row.owner_note_id)
                state = row.job_state if row.job_state is not None else "not_extracted"
                items.append(dict(
                    asset_id=id, state="ready" if row.state == "ready" else state,
                    error=row.last_error, coverage=row.coverage_json if row.state is not None else {},
                ))
            # A hidden owner before the first missing asset must still report its own error.
            notes.require_notes(tx.conn, tx.lid, *owners)
            sources.require_asset(len(items) == len(ids))
            return {"items": items}

        return response(request, read_current(read))

    @app.get("/api/v1/assets/{id}/pdf")
    def preview(id: str):
        def read(tx):
            a = owned_asset(tx, id)
            require(
                a.original_name.lower().endswith(".pdf"), "PDF_INVALID", "此附件不是 PDF", 422
            )
            return a

        a = read_current(read)
        return FileResponse(
            db.asset_root / a.storage_key,
            media_type="application/pdf",
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"},
        )
