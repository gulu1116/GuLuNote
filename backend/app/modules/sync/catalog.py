"""Lightweight navigation metadata; never return library-wide bodies."""

from fastapi import Request
from sqlalchemy import select
from app.core.types import iso
from app.main import response
from app.infrastructure.schema import heads
from app.modules.catalog.schema import folders, closure, tags
from app.modules.assets.schema import assets, refs
from app.modules.notes.schema import notes


def register(app, encode):
    db = app.state.db

    @app.get("/api/v1/sync/catalog")
    def catalog(request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            lib = db.identity(conn)
            lid = lib["id"]
            head = conn.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lid))
            cursor = encode({"epoch": lib["epoch"], "seq": head})
            blocked = (
                select(closure.c.descendant_id)
                .join(folders, folders.c.id == closure.c.ancestor_id)
                .where(folders.c.library_id == lid, folders.c.state != "active")
            )
            ff = [
                dict(f)
                for f in conn.execute(
                    select(folders).where(
                        folders.c.library_id == lid,
                        folders.c.is_root.is_(False),
                        folders.c.state == "active",
                        folders.c.id.not_in(blocked),
                    )
                ).mappings()
            ]
            tt = [
                dict(t)
                for t in conn.execute(select(tags).where(tags.c.library_id == lid)).mappings()
            ]
            aa = [
                dict(a)
                for a in conn.execute(
                    select(assets)
                    .join(notes, notes.c.id == assets.c.owner_note_id)
                    .where(
                        assets.c.library_id == lid,
                        assets.c.state == "ready",
                        notes.c.state == "active",
                        notes.c.folder_id.not_in(blocked),
                        assets.c.id.in_(
                            select(refs.c.asset_id).where(
                                refs.c.ref_kind.in_(["explicit", "current", "pending_insert"])
                            )
                        ),
                    )
                ).mappings()
            ]
            for f in ff:
                f["revision"] = str(f["revision"])
                f["trashed_at"] = iso(f["trashed_at"])
            for t in tt:
                t["revision"] = str(t["revision"])
            for a in aa:
                a["created_at"] = iso(a["created_at"])
                a.pop("storage_key")
        return response(request, {"start_cursor": cursor, "library_epoch": lib["epoch"], "folders": ff, "tags": tt, "assets": aa})
