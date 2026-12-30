"""Lightweight navigation metadata; never return library-wide bodies."""

from fastapi import Request
from sqlalchemy import select
from app.core.types import iso
from app.http import response
from app.infrastructure.db import library_rows, require_head
from app.infrastructure.pagination import encode_cursor
from app.modules.catalog.queries import blocked_descendants, folder, list_tags
from app.modules.catalog.schema import folders, closure
from app.modules.assets.queries import public_assets
from app.modules.assets.schema import assets
from app.modules.notes.schema import notes


def register(app, secret):
    db = app.state.db

    @app.get("/api/v1/sync/catalog")
    def catalog(request: Request, partial: bool = False, path_id: str | None = None):
        with db.versioned_library() as (conn, lib, head):
            lid = lib["id"]
            require_head(head)
            cursor = encode_cursor(secret, {"epoch": lib["epoch"], "seq": head["last_change_seq"]})
            blocked = blocked_descendants().where(folders.c.library_id == lid)
            opened = []
            if partial:
                if path_id:
                    folder(conn, lid, path_id)
                    opened = list(conn.scalars(select(closure.c.ancestor_id).where(
                        closure.c.library_id == lid, closure.c.descendant_id == path_id)))
                else:
                    opened = list(conn.scalars(select(folders.c.id).where(
                        folders.c.library_id == lid, folders.c.is_root.is_(True))))
            folder_rows = library_rows(
                conn, lid, folders, folders.c.is_root.is_(False), folders.c.state == "active",
                folders.c.id.not_in(blocked), folders.c.parent_id.in_(opened) if partial else True,
            )
            tag_rows = list_tags(conn, lid)
            asset_rows = [] if partial else public_assets(
                conn,
                select(assets).join(notes, notes.c.id == assets.c.owner_note_id).where(
                    assets.c.library_id == lid,
                    notes.c.state == "active",
                    notes.c.folder_id.not_in(blocked),
                ),
            )
            for row in folder_rows:
                row["revision"] = str(row["revision"])
                row["trashed_at"] = iso(row["trashed_at"])
            scope = {}
            if partial:
                scope = dict(opened=opened, library_id=lid, tree_revision=str(head["tree_revision"]))
        return response(request, {
            **scope, "start_cursor": cursor, "library_epoch": lib["epoch"],
            "folders": folder_rows, "tags": tag_rows, "assets": asset_rows,
        })
