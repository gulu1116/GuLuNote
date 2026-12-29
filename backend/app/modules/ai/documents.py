"""Explicit local extraction and page-level evidence. Original attachments stay immutable."""

from app.platform.processes import runtime_command, limited_run

import json
import subprocess
from sqlalchemy import select, update, delete
from fastapi import Request
from fastapi.responses import FileResponse
from app.core.types import Empty
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import internal
from app.operations import transact
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from app.worker.queue import enqueue, fenced, publish
from app.worker.registry import handlers
from .schema import documents
from . import sources, retrieval


def queue(tx, id, cmd):
    a = sources.asset(tx, id)
    notes.get(tx.conn, tx.lid, a["owner_note_id"])
    require(
        a["original_name"].lower().endswith(".pdf") and a["bytes"] <= 20 * 1024 * 1024,
        "PDF_INVALID",
        "请选择不超过 20 MB 的 PDF",
        422,
    )
    row = tx.conn.execute(select(documents).where(documents.c.asset_id == id)).mappings().first()
    if row and row["sha256"] == a["sha256"]:
        job_state = tx.conn.scalar(select(jobs.c.state).where(jobs.c.id == row["job_id"]))
        if row["state"] == "ready" or job_state in {"pending", "running", "retry_wait"}:
            return {"job_id": row["job_id"], "state": row["state"]}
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
        a = sources.asset(tx, id)
        notes.get(tx.conn, tx.lid, a["owner_note_id"])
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


def evidence(tx, scope, allowed, query):
    ids = scope.get("pdf_asset_ids", [])
    require(
        isinstance(ids, list)
        and len(ids) <= 4
        and all(isinstance(id, str) for id in ids)
        and len(set(ids)) == len(ids),
        "INVALID_INPUT",
        "每次最多选择 4 份 PDF",
        422,
    )
    pages = scope.get("pdf_pages", {})
    require(isinstance(pages, dict) and set(pages) == set(ids),
            "INVALID_INPUT", "请明确选择每份 PDF 的页码", 422)
    from app.modules.catalog.service import path
    words, rows, coverage = retrieval.terms(query), [], []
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
                    source_revision=allowed[a["owner_note_id"]]["revision"],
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


def cleanup_note(tx, id):
    from app.modules.assets.schema import assets

    tx.conn.execute(
        delete(documents).where(
            documents.c.asset_id.in_(select(assets.c.id).where(assets.c.owner_note_id == id))
        )
    )


def cleanup_asset(tx, id):
    tx.conn.execute(delete(documents).where(documents.c.asset_id == id))
    sources.invalidate(tx, "pdf", id)


def register(app):
    db = app.state.db

    @app.post("/api/v1/assets/{id}/ai-text")
    def extract(id: str, cmd: Empty, request: Request):
        return respond(
            request,
            transact(db, cmd, "POST /assets/" + id + "/ai-text", lambda tx: queue(tx, id, cmd)),
        )

    @app.get("/api/v1/ai/documents")
    def listing(request: Request, asset_ids: str = ""):
        ids = asset_ids.split(",") if asset_ids else []
        require(len(ids) <= 50, "INVALID_INPUT", "一次最多查看 50 份 PDF", 422)

        def read(tx):
            items = []
            for id in ids:
                a = sources.asset(tx, id)
                notes.get(tx.conn, tx.lid, a["owner_note_id"])
                row = (
                    tx.conn.execute(select(documents).where(documents.c.asset_id == id))
                    .mappings()
                    .first()
                )
                job = (
                    tx.conn.execute(select(jobs).where(jobs.c.id == row["job_id"]))
                    .mappings()
                    .first()
                    if row
                    else None
                )
                items.append(
                    {
                        "asset_id": id,
                        "state": "ready"
                        if row and row["state"] == "ready"
                        else job["state"]
                        if job
                        else "not_extracted",
                        "error": job["last_error"] if job else None,
                        "coverage": row["coverage_json"] if row else {},
                    }
                )
            return {"items": items}

        with db.engine.connect() as conn:
            epoch = db.identity(conn)["epoch"]
        return response(request, internal(db, epoch, read))

    @app.get("/api/v1/assets/{id}/pdf")
    def preview(id: str):
        def read(tx):
            a = sources.asset(tx, id)
            notes.get(tx.conn, tx.lid, a["owner_note_id"])
            require(
                a["original_name"].lower().endswith(".pdf"), "PDF_INVALID", "此附件不是 PDF", 422
            )
            return a

        with db.engine.connect() as conn:
            epoch = db.identity(conn)["epoch"]
        a = internal(db, epoch, read)
        return FileResponse(
            db.asset_root / a["storage_key"],
            media_type="application/pdf",
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"},
        )


notes.delete_hooks.append(cleanup_note)
handlers["pdf_extract"] = run
