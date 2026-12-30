from app import __version__
import os
from contextlib import asynccontextmanager
from importlib import import_module
from app.modules import MODULES, features
from fastapi import FastAPI, Request
from sqlalchemy import case, select, true
from app.boundary import install_boundary
from app.core.config import Config
from app.core.errors import require
from app.core.types import Empty, iso
from app.infrastructure.db import Database, library_rows
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.schema import alembic_version, heads, jobs
from app.infrastructure.uow import locked_library
from app.http import SESSION_COOKIE, response, session_token, write_command
from app.operations import lookup
from app.worker import queue


@asynccontextmanager
async def _lifespan(app):
    with app.state.db:
        yield


def create_app(config=None, management=False, lan=False):
    require(not (management and lan), "LOCAL_ONLY", "LAN cannot manage the server", 403)
    db = Database(config or Config.load())
    try:
        return _build_app(db, management, lan)
    except BaseException:
        # Verification may already have opened a connection before ASGI takes ownership.
        db.engine.dispose()
        raise


def _build_app(db, management, lan):
    config = db.config
    db.gate.check()
    db.verify()
    from app.modules.catalog.schema import sections

    session_secret(config.root)
    app = FastAPI(title="GuLuNote", version=__version__, lifespan=_lifespan)
    app.state.db = db
    app.state.management = management
    install_boundary(app, lan=lan)

    @app.get("/api/v1/health/live")
    def live(request: Request):
        return response(request, {"live": True})

    @app.get("/api/v1/health/ready")
    def ready(request: Request):
        db.gate.check()
        with db.engine.connect() as c:
            schema = c.execute(alembic_version.select()).scalar_one()
            lib = db.identity(c)
        return response(request, {"ready": True, "schema_version": schema}, lib["epoch"])

    @app.get("/api/v1/bootstrap")
    def bootstrap(request: Request):
        with db.read_library() as (c, lib):
            schema, auth, tree = c.execute(
                select(alembic_version.c.version_num, heads.c.authorization_version, heads.c.tree_revision)
                .select_from(heads.join(alembic_version, true()))
                .where(heads.c.library_id == lib["id"])
            ).one()
            config_values, feature_state = features.read(c, lib)
            roots = library_rows(c, lib["id"], sections)
        token = session_token(request, lib, management, issue=True)
        out = response(
            request,
            {
                "library_id": lib["id"],
                "library_epoch": lib["epoch"],
                "schema_version": schema,
                "api_version": "1",
                "timezone": lib["timezone"],
                "sections_ready": bool(roots),
                "sections": roots,
                "authorization_version": str(auth),
                "tree_revision": str(tree),
                "capabilities": {
                    **{k: config_values[k]["value"] for k in features.ACTIONS},
                    "task_actions_v1": True,
                    "edit_token_v1": True,
                    "note_recovery_v1": True,
                    "notes": bool(roots),
                    "lifecycle": True,
                    "lazy_notes": True,
                    "assets": True,
                    "ai": feature_state["ai"],
                    "feature_state": feature_state,
                    "settings_batch_v1": True,
                    "management": management,
                    "desktop_management": management and bool(os.getenv("GULUNOTE_DESKTOP_ROOT")),
                },
                "maintenance": {"active": db.gate.intent.exists()},
                "csrf_token": token,
            },
            lib["epoch"],
        )
        out.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return out

    @app.get("/api/v1/operations/{operation_id}")
    def operation(operation_id: str, library_epoch: str, request: Request):
        with locked_library(db) as tx:
            require(library_epoch == tx.epoch, "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
            row = lookup(tx, operation_id)
            if not row:
                return response(request, {"state": "unknown"}, tx.epoch)
            return response(
                request,
                {
                    "state": "committed",
                    "result": row["response_json"],
                    "status": row["http_status"],
                },
                tx.epoch,
                replayed=True,
            )

    @app.get("/api/v1/runtime/status")
    def runtime_status(request: Request):
        with db.engine.connect() as c:
            latest = c.execute(
                select(jobs.c.heartbeat_at).order_by(jobs.c.heartbeat_at.desc()).limit(1)
            ).scalar()
        return response(
            request,
            {
                "api": "running",
                "worker_last_heartbeat": iso(latest),
                "maintenance": db.gate.intent.exists(),
            },
        )

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: str, request: Request):
        with db.read_library() as (c, lib):
            result = queue.detail(c, lib, job_id)
        return response(request, result, lib["epoch"])

    @app.get("/api/v1/jobs")
    def list_jobs(request: Request, cursor: str | None = None, limit: int = 30):
        from app.infrastructure.pagination import offset_page
        from app.modules.ai.history import summarize_jobs

        with db.read_library() as (c, lib):
            def fetch(start, count):
                j = jobs.c
                # Sort small keys first. MySQL may otherwise try to fit an entire JSON result in sort_buffer.
                page = (select(j.id).where(j.library_id == lib["id"], j.epoch == lib["epoch"])
                        .order_by(j.created_at.desc(), j.id).offset(start).limit(count).subquery())
                records = c.execute(select(
                    j.id, j.type, j.state, j.phase, j.last_error, j.result_json, j.created_at,
                    case((j.type == "provider_test", j.payload_json)).label("provider"),
                ).join(page, j.id == page.c.id)).mappings().all()
                records.sort(key=lambda r: r.id)
                records.sort(key=lambda r: r.created_at, reverse=True)
                return records

            result = offset_page(fetch, cursor, limit, "jobs", session_secret(config.root))
            rows = [dict(row, created_at=iso(row.created_at)) for row in result["items"]]
            summarize_jobs(c, lib, rows)
        return response(request, {**result, "items": rows}, lib["epoch"])

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, command: Empty, request: Request):
        return write_command(request, command, lambda tx: queue.cancel(tx, job_id))

    for name in MODULES:
        import_module(f"app.modules.{name}.routes").register(app)
    from app.worker.registry import load_handlers
    load_handlers(api=True)
    if config.front.exists():
        from fastapi.responses import FileResponse

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str):
            require(not path.startswith("api/"), "NOT_FOUND", "接口不存在", 404)
            target = (config.front / path).resolve()
            require(target.is_relative_to(config.front), "INVALID_INPUT", "路径无效", 422)
            if path.startswith("assets/") or target.suffix:
                require(target.is_file(), "NOT_FOUND", "资源不存在", 404)
            target = target if target.is_file() else config.front / "index.html"
            return FileResponse(target, headers={"Cache-Control": "no-cache"})

    return app


# Factories are used by uvicorn so importing schemas for migration needs no live DB.
def api():
    return create_app()


def admin():
    return create_app(management=True)


def lan():
    return create_app(lan=True)
