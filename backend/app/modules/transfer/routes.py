import stat
from typing import Literal
from fastapi import Request
from fastapi.responses import FileResponse
from pydantic import Field
from app.core.types import Command
from app.core.errors import require
from app.http import read_snapshot, response, write_command
from .schema import transfers
from . import service


class Export(Command):
    kind: Literal["note_markdown", "folder_zip", "note_pdf", "project_zip"]
    target_ids: list[str]
    include_assets: bool = True


class ImportMarkdown(Command):
    title: str = Field(max_length=512)
    markdown: str
    target_folder_id: str | None = None
    conflict_policy: Literal["skip", "rename"] = "rename"


class ImportArchive(Command):
    archive_base64: str = Field(max_length=90 * 1024 * 1024)
    target_folder_id: str | None = None


class CommitImport(Command):
    project_mode: Literal["notes", "copy", "update"] = "notes"
    preview_token: str
    conflict_policy: Literal["skip", "rename"] = "rename"


def _snapshots(transfer, unavailable):
    payload = transfer["payload_json"]
    rows = payload.get("notes") if isinstance(payload, dict) else None
    require(
        isinstance(rows, list) and (rows or transfer["kind"] == "project_zip")
        and all(isinstance(row, dict) and "id" in row for row in rows),
        *unavailable,
    )
    return rows


def register(app):
    db = app.state.db
    from . import importer

    @app.get("/api/v1/maintenance/check")
    def diagnostics(request: Request):
        from .diagnostics import counts

        require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
        return read_snapshot(request, lambda conn, lib: counts(db, conn, lib["id"]))

    @app.post("/api/v1/imports/prepare")
    def prepare(cmd: ImportArchive, request: Request):
        return write_command(request, cmd, lambda tx: importer.prepare(db, tx, cmd))

    @app.post("/api/v1/imports/{id}/commit")
    def commit(id: str, cmd: CommitImport, request: Request):
        return write_command(request, cmd, lambda tx: importer.commit(db, tx, id, cmd))

    @app.post("/api/v1/exports")
    def export(cmd: Export, request: Request):
        return write_command(request, cmd, lambda tx: service.create_export(tx, cmd, db), status=202)

    @app.get("/api/v1/transfers/{id}")
    def get(id: str, request: Request):
        with db.read_library() as (c, lib):
            row = service.find(c, lib, id, transfers.c.id, transfers.c.kind,
                               transfers.c.state, transfers.c.job_id)
            require(row, "NOT_FOUND", "任务不存在", 404)
        return response(request, dict(row))

    @app.get("/api/v1/transfers/{id}/render")
    def render(id: str, request: Request):
        with db.read_library() as (c, lib):
            t = service.find(c, lib, id)
            unavailable = "NOT_FOUND", "渲染任务不存在", 404
            require(t and t["kind"] == "note_pdf", *unavailable)
            snapshots = _snapshots(t, unavailable)
            service.check_notes(c, t["library_id"], snapshots)
        return response(request, {"notes": snapshots})

    @app.get("/api/v1/transfers/{id}/download")
    def download(id: str):
        unavailable = "TRANSFER_NOT_READY", "文件未就绪", 409
        with db.read_library() as (c, lib):
            t = service.find(c, lib, id)
            require(t and t["state"] == "succeeded", *unavailable)
            snapshots = _snapshots(t, unavailable)
            service.check_notes(c, t["library_id"], snapshots)
        # A completed import has no output. Export files can also disappear after completion.
        require(t["result_key"], *unavailable)
        path = db.config.root / "exports" / t["result_key"]
        try:
            info = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        require(info and stat.S_ISREG(info.st_mode), *unavailable)
        return FileResponse(
            path, stat_result=info,
            filename="GuLuNote-export.pdf" if t["kind"] == "note_pdf" else "GuLuNote-export.zip",
            media_type="application/pdf" if t["kind"] == "note_pdf" else "application/zip",
        )

    @app.post("/api/v1/imports/markdown")
    def import_md(cmd: ImportMarkdown, request: Request):
        return write_command(request, cmd, lambda tx: importer.markdown(tx, cmd))
