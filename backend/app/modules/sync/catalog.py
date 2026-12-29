"""Lightweight navigation metadata; never return library-wide bodies."""

from fastapi import Request
from sqlalchemy import select
from app.core.types import iso
from app.http import response
from app.infrastructure.pagination import encode_cursor
from app.infrastructure.schema import heads
from app.modules.catalog.queries import blocked_descendants
from app.modules.catalog.schema import folders, closure, tags
from app.modules.assets.queries import public_assets
from app.modules.assets.schema import assets
from app.modules.notes.schema import notes


def register(app, secret):
    db = app.state.db

    @app.get("/api/v1/sync/catalog")
    def catalog(request: Request, partial: bool = False, path_id: str | None = None):
        with db.snapshot() as conn:
            lib = db.identity(conn)
            lid = lib["id"]
            head = conn.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lid))
            cursor = encode_cursor(secret, {"epoch": lib["epoch"], "seq": head})
            blocked = blocked_descendants().where(folders.c.library_id == lid)
            opened = []
            if partial:
                if path_id:
                    from app.modules.catalog.service import folder
                    folder(conn, lid, path_id)
                    opened = list(conn.scalars(select(closure.c.ancestor_id).where(
                        closure.c.library_id == lid, closure.c.descendant_id == path_id)))
                else:
                    opened = list(conn.scalars(select(folders.c.id).where(
                        folders.c.library_id == lid, folders.c.is_root.is_(True))))
            ff = [
                dict(f)
                for f in conn.execute(
                    select(folders).where(
                        folders.c.library_id == lid,
                        folders.c.is_root.is_(False),
                        folders.c.state == "active",
                        folders.c.id.not_in(blocked),
                        folders.c.parent_id.in_(opened) if partial else True,
                    )
                ).mappings()
            ]
            tt = [
                dict(t)
                for t in conn.execute(select(tags).where(tags.c.library_id == lid)).mappings()
            ]
            aa = [] if partial else public_assets(
                conn,
                select(assets).join(notes, notes.c.id == assets.c.owner_note_id).where(
                    assets.c.library_id == lid,
                    notes.c.state == "active",
                    notes.c.folder_id.not_in(blocked),
                ),
            )
            for f in ff:
                f["revision"] = str(f["revision"])
                f["trashed_at"] = iso(f["trashed_at"])
            for t in tt:
                t["revision"] = str(t["revision"])
            scope = {}
            if partial:
                scope = dict(opened=opened, library_id=lid, tree_revision=str(conn.scalar(
                    select(heads.c.tree_revision).where(heads.c.library_id == lid))))
        return response(request, {**scope, "start_cursor": cursor, "library_epoch": lib["epoch"], "folders": ff, "tags": tt, "assets": aa})
