from app.modules.captures.diary import import_markdown
from typing import Literal
from fastapi import Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select
from app.core.types import Command
from app.core.errors import require
from app.main import response, respond
from app.infrastructure.uow import transact
from app.modules.notes import service as notes
from app.modules.notes.routes import New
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


def register(app):
    db = app.state.db
    from . import importer

    @app.get("/api/v1/maintenance/check")
    def diagnostics(request: Request):
        from .diagnostics import counts

        require(app.state.management, "LOCAL_ONLY", "Use the management endpoint", 403)
        with db.gate.shared(), db.engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as conn:
            lib = db.identity(conn)
            return response(request, counts(db, conn, lib["id"]), lib["epoch"])

    @app.post("/api/v1/imports/prepare")
    def prepare(cmd: ImportArchive, request: Request):
        return respond(
            request,
            transact(db, cmd, "POST /imports/prepare", lambda tx: importer.prepare(db, tx, cmd)),
        )

    @app.post("/api/v1/imports/{id}/commit")
    def commit(id: str, cmd: CommitImport, request: Request):
        return respond(
            request,
            transact(
                db,
                cmd,
                "POST /imports/" + id + "/commit",
                lambda tx: importer.commit(db, tx, id, cmd),
            ),
        )

    @app.post("/api/v1/exports")
    def export(cmd: Export, request: Request):
        return respond(
            request,
            transact(
                db, cmd, "POST /exports", lambda tx: service.create_export(tx, cmd, db), status=202
            ),
        )

    @app.get("/api/v1/transfers/{id}")
    def get(id: str, request: Request):
        with db.engine.connect() as c:
            lib = db.identity(c)
            t = (
                c.execute(
                    select(transfers).where(
                        transfers.c.id == id,
                        transfers.c.library_id == lib["id"],
                        transfers.c.epoch == lib["epoch"],
                    )
                )
                .mappings()
                .first()
            )
            require(t, "NOT_FOUND", "任务不存在", 404)
        return response(request, {k: t[k] for k in ["id", "kind", "state", "job_id"]})

    @app.get("/api/v1/transfers/{id}/render")
    def render(id: str, request: Request):
        with db.engine.connect() as c:
            lib = db.identity(c)
            t = (
                c.execute(
                    select(transfers).where(
                        transfers.c.id == id,
                        transfers.c.library_id == lib["id"],
                        transfers.c.epoch == lib["epoch"],
                    )
                )
                .mappings()
                .first()
            )
            require(t and t["kind"] == "note_pdf", "NOT_FOUND", "渲染任务不存在", 404)
            for n in t["payload_json"]["notes"]:
                notes.get(c, lib["id"], n["id"])
        return response(request, {"notes": t["payload_json"]["notes"]})

    @app.get("/api/v1/transfers/{id}/download")
    def download(id: str):
        with db.engine.connect() as c:
            lib = db.identity(c)
            t = (
                c.execute(
                    select(transfers).where(
                        transfers.c.id == id,
                        transfers.c.library_id == lib["id"],
                        transfers.c.epoch == lib["epoch"],
                    )
                )
                .mappings()
                .first()
            )
            require(t and t["state"] == "succeeded", "TRANSFER_NOT_READY", "文件未就绪", 409)
            for n in t["payload_json"]["notes"]:
                notes.get(c, lib["id"], n["id"])
        return FileResponse(
            db.config.root / "exports" / t["result_key"],
            filename="GuLuNote-export.pdf" if t["kind"] == "note_pdf" else "GuLuNote-export.zip",
            media_type="application/pdf" if t["kind"] == "note_pdf" else "application/zip",
        )

    @app.post("/api/v1/imports/markdown")
    def import_md(cmd: ImportMarkdown, request: Request):
        def action(tx):
            from app.modules.notes.schema import notes as nt
            from app.modules.catalog.schema import sections

            target = cmd.target_folder_id or tx.conn.scalar(
                select(sections.c.root_folder_id).where(
                    sections.c.library_id == tx.lid, sections.c.code == "inbox"
                )
            )

            existing = tx.conn.scalar(
                select(nt.c.id)
                .where(
                    nt.c.library_id == tx.lid,
                    nt.c.folder_id == target,
                    nt.c.title == cmd.title,
                    nt.c.state == "active",
                )
                .order_by(nt.c.id)
                .limit(1)
            )
            if existing and cmd.conflict_policy == "skip":
                return {"skipped": True}
            return notes.create(
                tx,
                New(
                    operation_id=cmd.operation_id,
                    library_epoch=tx.epoch,
                    folder_id=cmd.target_folder_id,
                    title=cmd.title[:508] + "（导入）" if existing else cmd.title,
                    markdown=import_markdown(tx.conn, tx.lid, cmd.markdown.removeprefix("\ufeff")),
                ),
            )

        return respond(request, transact(db, cmd, "POST /imports/markdown", action))
