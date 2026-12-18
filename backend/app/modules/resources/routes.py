from collections import defaultdict
from fastapi import Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from app.core.errors import require
from app.core.types import Expected, iso
from app.infrastructure.uow import transact
from app.main import respond, response
from app.modules.ai.collections import query
from app.modules import features
from app.modules.ai.schema import collections
from app.modules.assets.schema import assets, refs
from app.modules.notes.schema import notes
from app.modules.projects.schema import projects, areas, project_links
from app.modules.tasks.schema import tasks
from .schema import clips, outcomes, saved_views, favorite_groups, favorite_members
from . import service, views


def switches(conn, library):
    settings = features.read(conn, library)[0]
    return {k: settings[k + "_enabled"]["value"] for k in ("projects", "clips", "views")}


def overview(conn, lid, enabled):
    def rows(q):
        return [dict(r) for r in conn.execute(q).mappings()]

    def summaries(table, *fields):
        return rows(
            select(table.c.id, table.c.title, table.c.revision, *fields)
            .where(table.c.library_id == lid)
            .order_by(table.c.title, table.c.id)
        )

    visible = query(conn, lid, {}).add_columns(
        notes.c.revision, notes.c.is_favorite, notes.c.note_type
    )
    note_rows = rows(visible)
    task_rows = rows(
        select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.status,
            tasks.c.revision,
            tasks.c.plan_start,
            tasks.c.due_date,
            tasks.c.end_utc,
        )
        .where(
            tasks.c.library_id == lid,
            tasks.c.trashed_at.is_(None),
            tasks.c.cancelled_at.is_(None),
            tasks.c.promoted_project_id.is_(None),
        )
        .order_by(tasks.c.updated_at.desc())
    )
    for t in task_rows:
        t["end_utc"] = iso(t["end_utc"])
    clip_rows = rows(
        select(
            *[col for col in clips.c if col.name not in {"excerpt", "annotation", "duplicate_key"}]
        )
        .where(clips.c.library_id == lid)
        .order_by(clips.c.created_at.desc(), clips.c.id.desc())
    )
    delivery_rows = rows(
        select(*[col for col in outcomes.c if col.name != "content"])
        .where(outcomes.c.library_id == lid)
        .order_by(outcomes.c.created_at.desc())
    )
    for row in clip_rows + delivery_rows:
        row["created_at"] = iso(row["created_at"])
    files = rows(
        select(
            assets.c.id,
            assets.c.original_name.label("title"),
            assets.c.mime,
            assets.c.bytes,
            assets.c.sha256,
            assets.c.owner_note_id,
            assets.c.created_at,
            assets.c.thumbnail_status,
        )
        .where(
            assets.c.library_id == lid,
            assets.c.state == "ready",
            assets.c.owner_note_id.in_(visible.with_only_columns(notes.c.id).order_by(None)),
        )
        .order_by(assets.c.created_at.desc())
    )
    dependencies = defaultdict(list)
    for ref in conn.execute(
        select(refs).join(assets, assets.c.id == refs.c.asset_id).where(assets.c.library_id == lid)
    ):
        dependencies[ref.asset_id].append(ref.ref_kind)
    for file in files:
        file["references"] = dependencies[file["id"]]
    return dict(
        enabled=enabled,
        clips=clip_rows if enabled["clips"] else [],
        outcomes=delivery_rows,
        notes=note_rows,
        tasks=task_rows,
        projects=summaries(projects, projects.c.status) if enabled["projects"] else [],
        areas=summaries(areas, areas.c.status) if enabled["projects"] else [],
        links=rows(select(project_links).where(project_links.c.library_id == lid)),
        collections=rows(select(collections).where(collections.c.library_id == lid)),
        views=summaries(saved_views, saved_views.c.filters) if enabled["views"] else [],
        groups=summaries(favorite_groups),
        stars=rows(select(favorite_members).where(favorite_members.c.library_id == lid)),
        files=files,
    )


def register(app):
    db = app.state.db

    def read(request, fn):
        with (
            db.gate.shared(),
            db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        ):
            lib = db.identity(conn)
            return response(
                request, jsonable_encoder(fn(conn, lib["id"], switches(conn, lib))), lib["epoch"]
            )

    def write(request, cmd, fn, *args):
        def check(tx):
            enabled = switches(tx.conn, tx.library)
            kind = request.url.path.split("/")[4]
            if kind == "stars":
                kind = {"view": "views", "project": "projects", "clip": "clips"}.get(cmd.kind)
            if kind in enabled:
                require(enabled[kind], "FEATURE_DISABLED", "Feature disabled", 403)
            if getattr(cmd, "project_id", None) or getattr(cmd, "area_id", None):
                require(enabled["projects"], "FEATURE_DISABLED", "Projects disabled", 403)

        return respond(
            request,
            transact(
                db, cmd, "POST " + request.url.path, lambda tx: fn(tx, *args, cmd), read_guard=check
            ),
        )

    @app.get("/api/v1/resources")
    def listing(request: Request):
        return read(request, overview)

    @app.get("/api/v1/resources/{kind}/{id}")
    def detail(request: Request, kind: str, id: str):
        def get(conn, lid, enabled):
            require(
                kind != "clips" or enabled["clips"], "FEATURE_DISABLED", "Clippings disabled", 403
            )
            table = clips if kind == "clips" else outcomes
            require(kind in ("clips", "outcomes"), "NOT_FOUND", "Unknown type", 404)
            row = (
                conn.execute(select(table).where(table.c.id == id, table.c.library_id == lid))
                .mappings()
                .first()
            )
            require(row, "NOT_FOUND", "Missing entry", 404)
            if table is clips:
                return dict(
                    excerpt=row["excerpt"],
                    annotation=row["annotation"],
                    revision=str(row["revision"]),
                )
            return dict(content=row["content"], revision=str(row["revision"]))

        return read(request, get)

    @app.post("/api/v1/resources/clips")
    def collect(request: Request, cmd: service.Clip):
        return write(request, cmd, service.create_clip)

    @app.post("/api/v1/resources/clips/{id}")
    def edit(request: Request, id: str, cmd: service.Reading):
        return write(request, cmd, service.change_clip, id)

    @app.post("/api/v1/resources/outcomes")
    def submit(request: Request, cmd: service.Outcome):
        return write(request, cmd, service.deliver)

    @app.post("/api/v1/resources/views")
    def save(request: Request, cmd: views.View):
        return write(request, cmd, views.save_view)

    @app.post("/api/v1/resources/groups")
    def create_group(request: Request, cmd: views.Group):
        return write(request, cmd, views.create_group)

    @app.post("/api/v1/resources/stars")
    def favorite(request: Request, cmd: views.Star):
        return write(request, cmd, views.star)

    @app.post("/api/v1/resources/{kind}/{id}/delete")
    def remove(request: Request, kind: str, id: str, cmd: Expected):
        require(kind in ("views", "groups"), "NOT_FOUND", "Unknown type", 404)
        return write(
            request, cmd, views.remove, saved_views if kind == "views" else favorite_groups, id
        )
