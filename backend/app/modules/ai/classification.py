"""Classification policy shared by model output, manual previews and preferences."""

from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update, delete
from app.core.errors import require
from app.core.types import Expected, Command, Counter, uid, now, iso
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import sections, folders, closure
from app.modules.notes.schema import notes
from .schema import (
    organization_drafts as drafts,
    classification_preferences as preferences,
    requests,
)


def destination(tx, id):
    folder = catalog.folder(tx.conn, tx.lid, id)
    code = tx.conn.scalar(select(sections.c.code).where(sections.c.id == folder["section_id"]))
    require(
        code in {"work", "study", "life"},
        "INVALID_INPUT",
        "归类目标请选择工作、学习或生活目录",
        422,
    )
    return folder


def validate_output(result, context):
    allowed = {f["folder_id"]: f for f in context}
    result["folder_candidates"] = [
        f
        for f in result["folder_candidates"]
        if f["folder_id"] in allowed and len(allowed[f["folder_id"]]["path"]) > 1
    ][:3]
    result["new_folder_proposals"] = [
        p
        for p in result.get("new_folder_proposals", [])
        if p["parent_id"] in allowed and len(p["segments"]) <= 3
    ][:3]
    result["format_version"] = 2


class Draft(Expected):
    selection: dict


class Preference(Command):
    keyword: str = Field(min_length=1, max_length=128)
    folder_id: str


class PreferenceState(Command):
    enabled: bool
    expected_revision: Counter | None = None


class PreferenceEdit(Preference):
    expected_revision: Counter


def register(app):
    db = app.state.db

    def owned(conn, lib, id):
        require(
            conn.scalar(
                select(requests.c.id).where(
                    requests.c.id == id,
                    requests.c.library_id == lib["id"],
                    requests.c.epoch == lib["epoch"],
                )
            ),
            "NOT_FOUND",
            "分析不存在",
            404,
        )

    @app.get("/api/v1/ai/analyses/{id}/selection")
    def draft(id: str, request: Request):
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            owned(conn, lib, id)
            row = (
                conn.execute(
                    select(drafts).where(drafts.c.id == id, drafts.c.epoch == lib["epoch"])
                )
                .mappings()
                .first()
            )
            return response(
                request,
                {
                    "selection": row["selection_json"] if row else None,
                    "revision": str(row["revision"] if row else 0),
                },
            )

    @app.put("/api/v1/ai/analyses/{id}/selection")
    def save(id: str, cmd: Draft, request: Request):
        def action(tx):
            owned(tx.conn, tx.library, id)
            require(
                set(cmd.selection) <= {"folder", "tags"}
                and isinstance(cmd.selection.get("folder", ""), str)
                and len(cmd.selection.get("folder", "")) <= 4096
                and isinstance(cmd.selection.get("tags", []), list)
                and len(cmd.selection.get("tags", [])) <= 30
                and all(
                    isinstance(t, str) and len(t) <= 128 for t in cmd.selection.get("tags", [])
                ),
                "INVALID_INPUT",
                "选择格式不正确",
                422,
            )
            row = tx.conn.execute(select(drafts).where(drafts.c.id == id)).mappings().first()
            revision = row["revision"] if row and row["epoch"] == tx.epoch else 0
            require(
                revision == int(cmd.expected_revision),
                "REVISION_CONFLICT",
                "另一页面已修改建议，请刷新后核对",
            )
            values = dict(
                library_id=tx.lid,
                epoch=tx.epoch,
                selection_json=cmd.selection,
                revision=revision + 1,
            )
            tx.conn.execute(
                update(drafts).where(drafts.c.id == id).values(**values)
                if row
                else drafts.insert().values(id=id, **values)
            )
            return {"revision": str(revision + 1)}

        return respond(request, transact(db, cmd, f"PUT /ai/analyses/{id}/selection", action))

    @app.get("/api/v1/ai/classification/preferences")
    def listing(request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            rows = [
                dict(r)
                for r in conn.execute(
                    select(preferences).where(preferences.c.library_id == lid)
                ).mappings()
            ]
        for row in rows:
            row["revision"] = str(row["revision"])
            row["updated_at"] = iso(row["updated_at"])
        return response(request, {"items": rows})

    @app.post("/api/v1/ai/classification/preferences")
    def create(cmd: Preference, request: Request):
        def action(tx):
            destination(tx, cmd.folder_id)
            word = cmd.keyword.strip()
            require(word, "INVALID_INPUT", "请输入分类关键词", 422)
            id = uid()
            tx.conn.execute(
                preferences.insert().values(
                    id=id,
                    library_id=tx.lid,
                    keyword=word,
                    folder_id=cmd.folder_id,
                    enabled=True,
                    revision=1,
                    updated_at=now(),
                )
            )
            return {"id": id}

        return respond(request, transact(db, cmd, "POST /ai/classification/preferences", action))

    @app.put("/api/v1/ai/classification/preferences/{id}")
    def edit(id: str, cmd: PreferenceEdit, request: Request):
        def action(tx):
            row = (
                tx.conn.execute(
                    select(preferences).where(
                        preferences.c.id == id, preferences.c.library_id == tx.lid
                    )
                )
                .mappings()
                .first()
            )
            require(row, "NOT_FOUND", "分类偏好不存在", 404)
            require(
                row["revision"] == int(cmd.expected_revision),
                "REVISION_CONFLICT",
                "偏好已变化，请刷新后核对",
            )
            destination(tx, cmd.folder_id)
            require(cmd.keyword.strip(), "INVALID_INPUT", "请输入分类关键词", 422)
            tx.conn.execute(
                update(preferences)
                .where(preferences.c.id == id)
                .values(
                    keyword=cmd.keyword.strip(),
                    folder_id=cmd.folder_id,
                    revision=row["revision"] + 1,
                    updated_at=now(),
                )
            )
            return {"id": id}

        return respond(
            request, transact(db, cmd, f"PUT /ai/classification/preferences/{id}", action)
        )

    @app.post("/api/v1/ai/classification/preferences/{id}/delete")
    def remove(id: str, cmd: Command, request: Request):
        def action(tx):
            tx.conn.execute(
                delete(preferences).where(
                    preferences.c.id == id, preferences.c.library_id == tx.lid
                )
            )
            return {"id": id}

        return respond(
            request, transact(db, cmd, f"POST /ai/classification/preferences/{id}/delete", action)
        )

    @app.put("/api/v1/ai/classification/preferences/{id}/state")
    def state(id: str, cmd: PreferenceState, request: Request):
        def action(tx):
            row = (
                tx.conn.execute(
                    select(preferences).where(
                        preferences.c.id == id, preferences.c.library_id == tx.lid
                    )
                )
                .mappings()
                .first()
            )
            require(row, "NOT_FOUND", "分类偏好不存在", 404)
            require(
                cmd.expected_revision is None or row["revision"] == int(cmd.expected_revision),
                "REVISION_CONFLICT",
                "偏好已变化，请刷新后核对",
            )
            if cmd.enabled:
                destination(tx, row["folder_id"])
            tx.conn.execute(
                update(preferences)
                .where(preferences.c.id == id)
                .values(enabled=cmd.enabled, revision=row["revision"] + 1, updated_at=now())
            )
            return {"id": id}

        return respond(
            request, transact(db, cmd, f"PUT /ai/classification/preferences/{id}/state", action)
        )

    @app.get("/api/v1/ai/organization/legacy-archive")
    def restored(request: Request):
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            blocked = (
                select(closure.c.descendant_id)
                .join(folders, folders.c.id == closure.c.ancestor_id)
                .where(closure.c.library_id == lid, folders.c.state != "active")
            )
            ids = list(
                conn.execute(
                    select(notes.c.id).where(
                        notes.c.library_id == lid,
                        notes.c.archived_at.is_not(None),
                        notes.c.state == "active",
                        notes.c.folder_id.not_in(blocked),
                    )
                ).scalars()
            )
        return response(request, {"note_ids": ids})
