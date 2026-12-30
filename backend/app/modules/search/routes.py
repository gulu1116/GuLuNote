from fastapi import Request
from datetime import UTC, datetime
from typing import Literal
from sqlalchemy import select
from app.infrastructure.schema import heads
from app.core.errors import require
from app.core.types import digest
from .cursor import encode, decode
from app.http import response
from . import service


def _utc(value):
    return value.astimezone(UTC).replace(tzinfo=None) if value and value.tzinfo is not None else value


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
        title_only: bool = False,
        limit: int = 30,
    ):
        scope = {"kind": scope_kind, "include_archived": False}
        if folder_id:
            scope["folder_id"] = folder_id
        if section_id:
            scope["section_id"] = section_id
        if note_ids:
            scope["note_ids"] = sorted(set(note_ids.split(",")))
        since, created = _utc(updated_since), _utc(created_since)
        require(1 <= limit <= 100, "INVALID_INPUT", "分页数量无效", 422)
        secret = (db.config.root / "secrets/session.key").read_bytes()
        with db.snapshot() as c:
            lib = db.identity(c)
            lid = lib["id"]
            head = c.execute(select(heads).where(heads.c.library_id == lid)).mappings().one()
            rev = head["search_revision"]
            binding = digest([lid, lib["epoch"], head["authorization_version"], head["tree_revision"],
                              rev, q, scope, tag_ids, favorite, sort, title_only, limit,
                              since.isoformat() if since else None,
                              created.isoformat() if created else None])
            tags = list(dict.fromkeys(tag_ids.split(","))) if tag_ids else []
            rows, more = service.search(
                c, lid, q, scope, tags, favorite, sort,
                since, created, after=decode(secret, binding, cursor), limit=limit,
                title_only=title_only,
            )
        result = dict(items=rows, has_more=more, search_revision=str(rev),
                      query_mode="title" if title_only else "keyword",
                      next_cursor=encode(secret, binding, rows[-1]) if more else None)
        return response(request, result)
