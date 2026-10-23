from fastapi import Request
from datetime import datetime, timezone
from typing import Literal
from sqlalchemy import select
from app.infrastructure.schema import heads
from app.infrastructure.pagination import page
from app.main import response
from . import service


def register(app):
    db = app.state.db

    @app.get("/api/v1/search")
    def search(
        request: Request,
        q: str = "",
        scope_kind: str = "all",
        folder_id: str | None = None,
        section_id: str | None = None,
        note_ids: str | None = None,
        tag_ids: str | None = None,
        favorite: bool | None = None,
        sort: Literal["relevance", "updated_desc"] = "relevance",
        updated_since: datetime | None = None,
        created_since: datetime | None = None,
        cursor: str | None = None,
        limit: int = 30,
    ):
        scope = {"kind": scope_kind}
        if folder_id:
            scope["folder_id"] = folder_id
        if section_id:
            scope["section_id"] = section_id
        if note_ids:
            scope["note_ids"] = sorted(set(note_ids.split(",")))
        since = updated_since
        if since and since.tzinfo is not None:
            since = since.astimezone(timezone.utc).replace(tzinfo=None)
        created = created_since
        if created and created.tzinfo is not None:
            created = created.astimezone(timezone.utc).replace(tzinfo=None)
        with db.engine.connect() as c:
            lid = db.identity(c)["id"]
            rev = c.scalar(select(heads.c.search_revision).where(heads.c.library_id == lid))
            rows = service.search(
                c,
                lid,
                q,
                scope,
                tag_ids.split(",") if tag_ids else [],
                favorite,
                sort,
                since,
                created,
            )
        result = page(
            rows,
            cursor,
            limit,
            [
                q,
                scope,
                tag_ids,
                favorite,
                sort,
                since.isoformat() if since else None,
                created.isoformat() if created else None,
                str(rev),
            ],
            (db.config.root / "secrets/session.key").read_bytes(),
        )
        result["search_revision"] = str(rev)
        result["query_mode"] = "keyword"
        return response(request, result)
