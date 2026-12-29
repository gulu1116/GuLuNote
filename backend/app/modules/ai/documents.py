"""Explicit local extraction and page-level evidence. Original attachments stay immutable."""

from app.platform.processes import runtime_command, limited_run

import json
import subprocess
from sqlalchemy import select, update, delete
from fastapi import Request
from fastapi.responses import FileResponse
from app.core.types import Empty
from app.core.errors import require
from app.http import response, write_command
from app.infrastructure.uow import internal, locked_epoch
from app.infrastructure.schema import jobs
from app.modules.assets.schema import assets
from app.modules.notes import service as notes
from app.worker.jobs import enqueue, fenced, publish
from .schema import documents
from . import sources, retrieval


def owned_asset(tx, id):
    row = sources.asset(tx, id)
    notes.get_many(tx.conn, tx.lid, [row["owner_note_id"]], check_only=True)
    return row


def queue(tx, id, cmd):
    a = owned_asset(tx, id)
    require(
        a["original_name"].lower().endswith(".pdf") and a["bytes"] <= 20 * 1024 * 1024,
        "PDF_INVALID",
        "请选择不超过 20 MB 的 PDF",
        422,
    )
    d = documents.c
    row = tx.conn.execute(
        select(d.sha256, d.job_id, d.state, jobs.c.state.label("job_state"))
        .outerjoin(jobs, jobs.c.id == d.job_id)
        .where(d.asset_id == id)
    ).first()
    if row and row.sha256 == a["sha256"] and (
        row.state == "ready" or row.job_state in {"pending", "running", "retry_wait"}
    ):
        return {"job_id": row.job_id, "state": row.state}
    jid = enqueue(
        tx,
        "pdf_extract",
        {"asset_id": id, "sha256": a["sha256"]},
        "pdf:" + cmd.operation_id,
        max_attempts=1,
    )
    tx.conn.execute(delete(documents).where(documents.c.asset_id == id))
    tx.conn.execute(
        documents.insert().values(
            asset_id=id,
            library_id=tx.lid,
            sha256=a["sha256"],
            state="queued",
            job_id=jid,
            pages_json=[],
            coverage_json={},
        )
    )
    return {"job_id": jid, "state": "queued"}


def run(db, job):
    id = job["payload_json"]["asset_id"]

    def prepare(tx):
        fenced(tx, job)
        a = owned_asset(tx, id)
        require(a["sha256"] == job["payload_json"]["sha256"], "SOURCES_CHANGED", "PDF 已变化")
        return a

    a = internal(db, job["epoch"], prepare)
    try:
        proc = limited_run(
            runtime_command("pdf-extract", str(db.asset_root / a["storage_key"])),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        result = json.loads(proc.stdout) if proc.returncode == 0 else {"error": "PDF_LIMIT"}
    except (subprocess.TimeoutExpired, ValueError):
        result = {"error": "PDF_LIMIT"}
    require(not result.get("error"), result.get("error", "PDF_INVALID"), "PDF 文字读取未完成", 422)
    require(result.get("sha256") == a["sha256"], "SOURCES_CHANGED", "附件校验不一致")

    def finish(tx):
        prepare(tx)
        tx.conn.execute(
            update(documents)
            .where(documents.c.asset_id == id, documents.c.job_id == job["id"])
            .values(state="ready", pages_json=result["pages"], coverage_json=result["coverage"])
        )
        return {"asset_id": id, **result["coverage"]}

    publish(db, job, finish)


def evidence(tx, scope, allowed, words):
    ids = scope.get("pdf_asset_ids", [])
    require(sources.valid_ids(ids), "INVALID_INPUT", "每次最多选择 4 份 PDF", 422)
    pages = scope.get("pdf_pages", {})
    require(isinstance(pages, dict) and set(pages) == set(ids),
            "INVALID_INPUT", "请明确选择每份 PDF 的页码", 422)
    from app.modules.catalog.service import path
    rows, coverage = [], []
    for id in ids:
        a = sources.asset(tx, id)
        require(
            a["owner_note_id"] in allowed, "AGENT_SCOPE_VIOLATION", "PDF 不在本次笔记范围内", 422
        )
        doc = (
            tx.conn.execute(select(documents).where(documents.c.asset_id == id)).mappings().first()
        )
        require(
            doc and doc["library_id"] == tx.lid and doc["state"] == "ready" and doc["sha256"] == a["sha256"],
            "PDF_NOT_READY",
            "请先读取所选 PDF 的文字",
            422,
        )
        owner = allowed[a["owner_note_id"]]
        original_path = [f["name"] for f in path(tx.conn, tx.lid, owner["folder_id"])]
        by_page = {p["page"]: p for p in doc["pages_json"]}
        selected = pages[id]
        require(isinstance(selected, list) and 0 < len(selected) <= 4 - len(rows)
                and all(type(i) is int and i in by_page for i in selected)
                and len(set(selected)) == len(selected),
                "INVALID_INPUT", "请选择可读取的页码，合计最多四页", 422)
        chosen = [by_page[i] for i in selected]
        coverage.append(
            {
                "asset_id": id,
                "name": a["original_name"],
                **doc["coverage_json"],
                "selected_pages": [p["page"] for p in chosen],
            }
        )
        for page in chosen:
            rows.append(
                dict(
                    note_id=a["owner_note_id"],
                    source_kind="pdf",
                    source_id=id,
                    source_revision=owner["revision"],
                    content_hash=a["sha256"],
                    title=a["original_name"] + f" · 第 {page['page']} 页",
                    path_json=[*original_path, owner["title"], "PDF"],
                    metadata_json={"partial": len(page["text"]) > 4000},
                    anchor=str(page["page"]),
                    state="active",
                    excerpt=retrieval.excerpt(page["text"], words, 4000),
                )
            )
    return rows, coverage


def register(app):
    db = app.state.db

    def read_current(action):
        # Keep the epoch and maintenance checks without recording a library write.
        with db.engine.connect() as conn:
            epoch = db.identity(conn)["epoch"]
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
            a, d, j = assets.c, documents.c, jobs.c
            query = (
                sources.asset_query(tx, ids)
                .outerjoin(documents, d.asset_id == a.id)
                .outerjoin(jobs, j.id == d.job_id)
                .with_only_columns(a.id, a.owner_note_id, d.state, d.coverage_json,
                                   j.state.label("job_state"), j.last_error)
            )
            found = {row.id: row for row in tx.conn.execute(query)}
            items, owners = [], []
            for id in ids:
                # Match the ID column's PAD SPACE comparison but echo the caller's spelling.
                row = found.get(id.rstrip(" "))
                if row is None:
                    break
                owners.append(row.owner_note_id)
                state = row.job_state if row.job_state is not None else "not_extracted"
                items.append(dict(
                    asset_id=id, state="ready" if row.state == "ready" else state,
                    error=row.last_error, coverage=row.coverage_json if row.state is not None else {},
                ))
            # A hidden owner before the first missing asset must still report its own error.
            notes.get_many(tx.conn, tx.lid, owners, check_only=True)
            sources.require_asset(len(items) == len(ids))
            return {"items": items}

        return response(request, read_current(read))

    @app.get("/api/v1/assets/{id}/pdf")
    def preview(id: str):
        def read(tx):
            a = owned_asset(tx, id)
            require(
                a["original_name"].lower().endswith(".pdf"), "PDF_INVALID", "此附件不是 PDF", 422
            )
            return a

        a = read_current(read)
        return FileResponse(
            db.asset_root / a["storage_key"],
            media_type="application/pdf",
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"},
        )
