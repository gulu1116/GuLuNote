from typing import Literal
from pydantic import Field, StrictBool, AwareDatetime
from fastapi import Request
from sqlalchemy import select, delete, update, func
from app.core.types import Command, Expected, Counter, name_parts, uid
from app.core.errors import require
from app.main import response, respond, valid_session
from app.infrastructure import lan_scope
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.uow import transact
from app.infrastructure.edit import note_proof, check
from app.infrastructure.schema import heads
from app.modules.catalog.schema import tags, note_tags
from app.modules.properties import NoteType, TextFields
from . import service, editing, lifecycle
from .schema import notes, versions
from app.modules.catalog.schema import folders, closure


class New(Command):
    folder_id: str | None = None
    title: str = Field(default="", max_length=512)
    markdown: str = ""


class Save(Command):
    edited_at: AwareDatetime | None = None
    writer_id: str
    client_seq: Counter
    base_revision: Counter
    base_content_hash: str | None = None
    save_kind: Literal["auto", "manual"]
    title: str = Field(max_length=512)
    markdown: str


class Restore(Command):
    version_id: str
    current_revision: Counter


class ConfirmRestore(Restore):
    preview_token: str


class Metadata(Expected, TextFields):
    note_type: NoteType | None = None
    title: str | None = Field(default=None, max_length=512)
    target_folder_id: str | None = None
    expected_tree_revision: Counter | None = None
    add_tag_ids: list[str] = []
    remove_tag_ids: list[str] = []
    new_tag_names: list[str] = []


class Move(Expected):
    target_folder_id: str


class Rename(Expected):
    title: str = Field(min_length=1, max_length=512)


class Flag(Expected):
    value: bool


class FlagTarget(Expected):
    value: StrictBool


class Tags(Expected):
    tag_ids: list[str]


class Tag(Command):
    name: str


class Preview(Command):
    target_type: Literal["note", "folder"]
    target_id: str


class RecoverGroup(Expected):
    target_folder_id: str | None = None
    new_name: str | None = None


class Recycle(Expected):
    preview_token: str


class Delete(Command):
    preview_token: str


def register(app):
    from app.modules import object_history
    object_history.register(app)
    from . import batch, tag_changes
    batch.register(app)
    tag_changes.register(app)
    db = app.state.db

    def write(request, cmd, route, action, guard=None):
        return respond(request, transact(db, cmd, route, action, read_guard=guard))

    from . import structure
    structure.register(app, write)

    def refresh(tx):
        require(False, "REVISION_CONFLICT", "Keep your input and refresh before editing")

    @app.post("/api/v1/notes")
    def create(cmd: New, request: Request):
        def action(tx):
            result = service.create(tx, cmd)
            return editing.detail(db, tx.conn, tx.library, result["id"])
        return write(request, cmd, "POST /notes", action)

    @app.get("/api/v1/notes")
    def listing(
        request: Request,
        folder_id: str | None = None,
        cursor: str | None = None,
        limit: int = 30,
        include_archived: bool = False,
        archived_only: bool = False,
        section_id: str | None = None,
        tag_id: str | None = None,
        favorite: bool = False,
        sort: Literal["time", "title", "created"] = "time",
        under: str | None = None,
        note_ids: str | None = None,
        home: bool = False,
        count: bool = False,
        section_counts: bool = False,
    ):
        from app.infrastructure.pagination import query_page

        from app.modules.catalog.schema import closure
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            library = db.identity(c)
            lid = library["id"]
            q = select(
                *[col for col in notes.c if col.name != "markdown"],
                func.substring(notes.c.markdown, 1, 320).label("excerpt"), folders.c.section_id,
            ).join(folders, folders.c.id == notes.c.folder_id).where(
                notes.c.library_id == lid, notes.c.state == "active", folders.c.library_id == lid,
                folders.c.state == "active", notes.c.folder_id.not_in(
                    select(closure.c.descendant_id).join(folders, folders.c.id == closure.c.ancestor_id)
                    .where(folders.c.library_id == lid, folders.c.state != "active"))
            )
            if archived_only:
                q = q.where(notes.c.archived_at.is_not(None))
            elif not include_archived:
                q = q.where(notes.c.archived_at.is_(None))
            if section_counts:
                from app.modules.catalog.schema import sections

                require(not any([cursor, section_id, folder_id, favorite, tag_id, include_archived,
                                 archived_only, under, note_ids, home]), "INVALID_INPUT", "Use library scope", 422)
                counts = q.with_only_columns(sections.c.code, func.count()).join(
                    sections, sections.c.id == folders.c.section_id
                ).group_by(sections.c.code)
                return response(request, dict(counts=dict(c.execute(counts).all()),
                                               library_id=lid, library_epoch=library["epoch"]))
            if folder_id:
                q = q.where(notes.c.folder_id == folder_id)
            if section_id:
                q = q.where(folders.c.section_id == section_id)
            if favorite:
                q = q.where(notes.c.is_favorite.is_(True))
            if tag_id:
                q = q.where(notes.c.id.in_(select(note_tags.c.note_id).where(
                    note_tags.c.library_id == lid, note_tags.c.tag_id == tag_id)))
            if under:
                q = q.where(notes.c.folder_id.in_(select(closure.c.descendant_id).where(
                    closure.c.library_id == lid, closure.c.ancestor_id == under)))
            if note_ids:
                ids = note_ids.split(",")
                require(len(ids) <= 50, "INVALID_INPUT", "Too many notes", 422)
                q = q.where(notes.c.id.in_(ids))
            revision, tree = c.execute(select(heads.c.search_revision, heads.c.tree_revision)
                                       .where(heads.c.library_id == lid)).one()
            if home:
                from .dashboard import home as dashboard
                require(not any([cursor, section_id, folder_id, favorite, tag_id, include_archived,
                                 archived_only, under, note_ids]), "INVALID_INPUT", "Use home scope", 422)
                return response(request, dashboard(c, q, library, tree))
            order = {"time": notes.c.updated_at.desc(), "title": notes.c.title,
                     "created": notes.c.created_at.desc()}[sort]
            result = query_page(
                c, q.order_by(notes.c.is_pinned.desc(), order, notes.c.id),
                cursor, limit, [lid, library["epoch"], folder_id, str(revision), str(tree),
                                include_archived, archived_only, section_id, tag_id, favorite,
                                sort, under, note_ids],
                (db.config.root / "secrets/session.key").read_bytes(),
            )
            if count:
                result["total"] = c.scalar(q.with_only_columns(func.count(notes.c.id)))
            rows = [service.public(r, False) for r in result["items"]]
            names = {}
            for nid, name in c.execute(
                select(note_tags.c.note_id, tags.c.name).join(tags, tags.c.id == note_tags.c.tag_id)
                .where(note_tags.c.library_id == lid, note_tags.c.note_id.in_([r["id"] for r in rows]))
            ):
                names.setdefault(nid, []).append(name)
            for row in rows:
                row["tags"] = names.get(row["id"], [])
        return response(request, {**result, "items": rows, "library_epoch": library["epoch"],
                                  "library_id": lid, "tree_revision": str(tree)})

    @app.put("/api/v1/notes/{id}/title")
    def rename(id: str, cmd: Rename, request: Request):
        return write(request, cmd, "PUT /notes/" + id + "/title", refresh)

    @app.put("/api/v1/notes/{id}/archive")
    def archive(id: str, cmd: Flag, request: Request):
        def action(tx):
            original = editing.detail(db, tx.conn, tx.library, id)
            check(cmd, original, cmd.expected_revision)
            return lifecycle.archive(tx, id, cmd)

        return write(request, cmd, f"PUT /notes/{id}/archive", action,
                     lambda tx: service.get(tx.conn, tx.lid, id))

    @app.post("/api/v1/recycle-previews")
    def recycle_preview(cmd: Preview, request: Request):
        return write(request, cmd, "POST /recycle-previews", lambda tx: lifecycle.preview(tx, cmd))

    @app.post("/api/v1/notes/{id}/trash")
    def trash_note(id: str, cmd: Recycle, request: Request):
        return write(request, cmd, f"POST /notes/{id}/trash",
                     lambda tx: lifecycle.trash(tx, id, "note", cmd))

    @app.post("/api/v1/folders/{id}/trash")
    def trash_folder(id: str, cmd: Recycle, request: Request):
        return write(request, cmd, f"POST /folders/{id}/trash",
                     lambda tx: lifecycle.trash(tx, id, "folder", cmd))

    def visible_group(request, note_id, library_id, library_epoch):
        # A missing body (including a sync tombstone) is not evidence of recovery.
        with db.gate.shared(), db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            library = db.identity(conn)
            if not note_id or (library_id, library_epoch) != (library["id"], library["epoch"]):
                return None
            secret = lan_scope.scoped(session_secret(db.config.root), lan_scope.opening.get())
            if not valid_session(request.cookies.get("gulunote_session", ""), secret, library,
                                 app.state.management):
                return None
            member = conn.execute(select(notes.c.id, notes.c.folder_id, notes.c.trash_group_id).where(
                notes.c.library_id == library_id, notes.c.id == note_id, notes.c.state == "trashed")).first()
            if not member or member.id != note_id or not member.trash_group_id:
                return None
            group = member.trash_group_id
            if group == note_id:
                return {"kind": "note", "id": note_id}
            root = conn.scalar(select(folders.c.id).join(
                closure, closure.c.ancestor_id == folders.c.id).where(
                folders.c.library_id == library_id, folders.c.id == group,
                folders.c.state == "trashed", folders.c.trash_group_id == group,
                closure.c.library_id == library_id, closure.c.descendant_id == member.folder_id))
            if root == group:
                return {"kind": "folder", "id": group}
            return None

    @app.get("/api/v1/trash")
    def trash_listing(request: Request, kind: Literal["task", "note", "folder"] | None = None, note_id: str | None = None, library_id: str | None = None,
                      library_epoch: str | None = None):
        if kind == "task":
            from app.modules.tasks import links
            from app.modules.tasks.schema import tasks
            with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
                lib = db.identity(conn)
                rows = conn.execute(select(tasks).where(
                    tasks.c.library_id == lib["id"], tasks.c.trashed_at.is_not(None)
                ).order_by(tasks.c.trashed_at.desc(), tasks.c.id)).mappings().all()
                items = [dict(t, kind="task") for t in links.signed_rows(db, conn, lib, rows)]
                return response(request, {"items": items})
        if any(value is not None for value in (note_id, library_id, library_epoch)):
            group = visible_group(request, note_id, library_id, library_epoch)
            return response(request, {"group": group})
        with db.engine.connect() as conn:
            lid = db.identity(conn)["id"]
            items = []
            for table, label in [(notes, "note"), (folders, "folder")]:
                if kind and kind != label:
                    continue
                for item in conn.execute(
                    select(table).where(
                        table.c.library_id == lid,
                        table.c.state == "trashed",
                        table.c.trash_group_id == table.c.id,
                    )
                ).mappings():
                    items.append(
                        {
                            "id": item["id"],
                            "kind": label,
                            "title": item.get("title", item.get("name")),
                            "revision": str(item["revision"]),
                            "library_epoch":db.identity(conn)["epoch"], "library_id":lid,
                            "trashed_at": service.iso(item["trashed_at"]),
                        }
                    )
        return response(
            request, {"items": sorted(items, key=lambda r: r["trashed_at"], reverse=True)}
        )

    @app.post("/api/v1/trash/{kind}/{id}/restore")
    def restore_trash(kind: Literal["note", "folder", "task"], id: str, cmd: RecoverGroup, request: Request):
        def action(tx):
            if kind == "task":
                from app.modules.tasks import links, service as task_service
                from app.infrastructure.edit import task_proof
                old = task_service.find(tx.conn, tx.lid, id)
                check(cmd, task_proof(db, tx.conn, tx.library, old), cmd.expected_revision)
                task_service.transition(tx, old, "restore")
                return links.signed(db, tx, id)
            # transact has already checked any supplied version against the locked head.
            # Older requests may omit it only when replaying a committed result.
            require(cmd.authorization_version is not None, "AUTHORIZATION_CHANGED",
                    "请重新读取回收站并再次选择恢复对象", 403)
            return lifecycle.restore(tx, id, kind, cmd)

        return write(request, cmd, "POST /trash/" + kind + "/" + id + "/restore", action)

    @app.post("/api/v1/trash/previews")
    def purge_preview(cmd: Preview, request: Request):
        from types import SimpleNamespace

        return write(
            request,
            cmd,
            "POST /trash/previews",
            lambda tx: service.preview(
                tx, SimpleNamespace(target_type="trash_" + cmd.target_type, target_id=cmd.target_id)
            ),
        )

    @app.get("/api/v1/notes/{id}")
    def get(id: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            library = db.identity(c)
            data = editing.detail(db, c, library, id)
        return response(request, data)

    @app.put("/api/v1/notes/{id}/content")
    def save(id: str, cmd: Save, request: Request):
        def action(tx):
            def current():
                row = service.public(service.get(tx.conn, tx.lid, id))
                return note_proof(db, tx.conn, tx.library, row)

            original = current()
            check(cmd, original, cmd.base_revision)
            require(cmd.base_content_hash == original["content_hash"], "REVISION_CONFLICT",
                    "Export your input and compare the original content")
            result = service.save(tx, id, cmd, user_edit=True)
            return {**result, **current()}

        return write(
            request,
            cmd,
            "PUT /notes/" + id + "/content",
            action,
            lambda tx: service.get(tx.conn, tx.lid, id),
        )

    @app.get("/api/v1/notes/{id}/versions")
    def history(id: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            lib = db.identity(c)
            lid = lib["id"]
            service.get(c, lid, id)
            rows = [
                dict(r)
                for r in c.execute(
                    select(*[col for col in versions.c if col.name != "markdown"])
                    .where(versions.c.note_id == id, versions.c.library_id == lid)
                    .order_by(versions.c.created_at.desc(), versions.c.id.desc())
                ).mappings()
            ]
            for r in rows:
                r["created_at"] = service.iso(r["created_at"])
                r["library_epoch"] = lib["epoch"]
        return response(request, {"items": rows, "has_more": False, "next_cursor": None})

    @app.get("/api/v1/notes/{id}/versions/{vid}")
    def version(id: str, vid: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            lib = db.identity(c)
            lid = lib["id"]
            service.get(c, lid, id)
            v = (
                c.execute(
                    select(versions).where(
                        versions.c.note_id == id, versions.c.id == vid, versions.c.library_id == lid
                    )
                )
                .mappings()
                .first()
            )
            require(v, "NOT_FOUND", "历史版本不存在", 404)
            v = dict(v)
            v["library_epoch"] = lib["epoch"]
            v["created_at"] = service.iso(v["created_at"])
        return response(request, v)

    @app.patch("/api/v1/notes/{id}/metadata")
    def metadata(id: str, cmd: Metadata, request: Request):
        return write(request, cmd, f"PATCH /notes/{id}/metadata",
                     lambda tx: editing.patch(db, tx, id, cmd),
                     lambda tx: service.get(tx.conn, tx.lid, id))

    @app.post("/api/v1/notes/{id}/restore-preview")
    def restore_preview(id: str, cmd: Restore, request: Request):
        return write(request, cmd, f"POST /notes/{id}/restore-preview",
                     lambda tx: editing.recovery(db, tx, id, cmd),
                     lambda tx: service.get(tx.conn, tx.lid, id))

    @app.post("/api/v1/notes/{id}/restore")
    def restore(id: str, cmd: ConfirmRestore, request: Request):
        return write(request, cmd, f"POST /notes/{id}/restore",
                     lambda tx: editing.recovery(db, tx, id, cmd, True),
                     lambda tx: service.get(tx.conn, tx.lid, id))

    @app.post("/api/v1/notes/{id}/move")
    def move(id: str, cmd: Move, request: Request):
        return write(
            request,
            cmd,
            "POST /notes/" + id + "/move",
            refresh,
            lambda tx: service.get(tx.conn, tx.lid, id),
        )

    def flag(request, id, cmd, kind, field):
        def action(tx):
            row = service.public(service.get(tx.conn, tx.lid, id))
            original = note_proof(db, tx.conn, tx.library, row)
            check(cmd, original, cmd.expected_revision)
            if row[field] == cmd.value:
                return {**original, field: cmd.value}
            service.metadata(tx, id, cmd, kind)
            updated = service.public(service.get(tx.conn, tx.lid, id))
            tx.event(
                "note", id, kind, int(row["revision"]), int(updated["revision"]),
                delta={field: cmd.value, "previous": row[field]},
            )
            return {**note_proof(db, tx.conn, tx.library, updated), field: updated[field]}

        return write(
            request,
            cmd,
            f"PUT /notes/{id}/{kind}",
            action,
            lambda tx: service.get(tx.conn, tx.lid, id),
        )

    @app.put("/api/v1/notes/{id}/favorite")
    def favorite(id: str, cmd: FlagTarget, request: Request):
        return flag(request, id, cmd, "favorite", "is_favorite")

    @app.put("/api/v1/notes/{id}/pin")
    def pin(id: str, cmd: FlagTarget, request: Request):
        return flag(request, id, cmd, "pin", "is_pinned")

    @app.put("/api/v1/notes/{id}/tags")
    def set_tags(id: str, cmd: Tags, request: Request):
        return write(
            request,
            cmd,
            "PUT /notes/" + id + "/tags",
            refresh,
            lambda tx: service.get(tx.conn, tx.lid, id),
        )

    @app.get("/api/v1/tags")
    def get_tags(request: Request):
        with db.engine.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    select(tags).where(tags.c.library_id == db.identity(c)["id"])
                ).mappings()
            ]
            for r in rows:
                r["revision"] = str(r["revision"])
        return response(request, {"items": rows})

    @app.post("/api/v1/tags")
    def create_tag(cmd: Tag, request: Request):
        def action(tx):
            n, k, h = name_parts(cmd.name, 128)
            require(
                not tx.conn.scalar(
                    select(tags.c.id).where(tags.c.library_id == tx.lid, tags.c.name_key_hash == h)
                ),
                "NAME_CONFLICT",
                "标签已存在",
            )
            id = uid()
            tx.conn.execute(
                tags.insert().values(
                    id=id, library_id=tx.lid, name=n, name_key=k, name_key_hash=h, revision=1
                )
            )
            tx.change("tag", id, 1)
            return {"id": id, "revision": "1"}

        return write(request, cmd, "POST /tags", action)

    @app.post("/api/v1/tags/{id}/delete")
    def delete_tag(id: str, cmd: Expected, request: Request):
        def action(tx):
            t = (
                tx.conn.execute(select(tags).where(tags.c.id == id, tags.c.library_id == tx.lid))
                .mappings()
                .first()
            )
            require(t, "NOT_FOUND", "标签不存在", 404)
            require(t["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "标签已变化")
            ids = list(
                tx.conn.execute(
                    select(note_tags.c.note_id).where(note_tags.c.tag_id == id)
                ).scalars()
            )
            tx.conn.execute(
                update(notes).where(notes.c.id.in_(ids)).values(revision=notes.c.revision + 1)
            )
            tx.conn.execute(delete(note_tags).where(note_tags.c.tag_id == id))
            tx.conn.execute(delete(tags).where(tags.c.id == id))
            tx.head["search_revision"] += 1
            tx.change("tag", id, 0, "delete")
            return {"id": id}

        return write(request, cmd, "POST /tags/" + id + "/delete", action)

    @app.post("/api/v1/deletion-previews")
    def preview(cmd: Preview, request: Request):
        return write(request, cmd, "POST /deletion-previews", lambda tx: service.preview(tx, cmd))

    @app.post("/api/v1/deletions")
    def deletion(cmd: Delete, request: Request):
        return write(request, cmd, "POST /deletions", lambda tx: service.delete_confirm(tx, cmd))
