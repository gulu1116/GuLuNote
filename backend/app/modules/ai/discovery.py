"""Explainable local relationships; model-based comparisons remain user initiated."""

from sqlalchemy import select
from fastapi import Request
from app.main import response
from app.modules.notes import service
from app.modules.notes.schema import notes
from app.modules.catalog.service import path
from . import retrieval


def related(conn, lid, id, include_archived=False):
    current = service.get(conn, lid, id)
    words = retrieval.terms(current["title"])
    # A small explicit vocabulary comes from the current content when the title is generic.
    words += retrieval.terms(current["markdown"][:4000])[:40]
    words = list(dict.fromkeys(w for w in words if len(w) >= 2))
    query = select(notes).where(
        notes.c.library_id == lid, notes.c.id != id, notes.c.state == "active"
    )
    if not include_archived:
        query = query.where(notes.c.archived_at.is_(None))
    found = []
    for n in conn.execute(query).mappings():
        duplicate = (
            len(current["markdown"].strip()) >= 20
            and n["markdown"].strip() == current["markdown"].strip()
        )
        common = [w for w in words if w in retrieval.norm(n["title"] + "\n" + n["markdown"])]
        score = retrieval.rank(n, words)
        if not duplicate and (len(common) < 2 or score < 12):
            continue
        common = sorted(common, key=lambda w: (-len(w), w))[:5]
        found.append(
            {
                "id": n["id"],
                "title": n["title"],
                "revision": str(n["revision"]),
                "content_hash": n["content_hash"],
                "path": [f["name"] for f in path(conn, lid, n["folder_id"])],
                "archived": bool(n["archived_at"]),
                "duplicate": duplicate,
                "reason": "正文相同（忽略首尾空白）"
                if duplicate
                else "共同词语：" + "、".join(common),
                "excerpt": retrieval.excerpt(n["markdown"], words, 400),
                "rank": score,
            }
        )
    found.sort(key=lambda n: (-int(n["duplicate"]), -n["rank"], n["id"]))
    return {
        "items": [{k: v for k, v in n.items() if k != "rank"} for n in found[:8]],
        "method": "lexical",
        "source_revision": str(current["revision"]),
    }


def register(app):
    @app.get("/api/v1/notes/{id}/related")
    def listing(id: str, request: Request, include_archived: bool = False):
        with app.state.db.engine.connect() as conn:
            lib = app.state.db.identity(conn)
            result = related(conn, lib["id"], id, include_archived)
        return response(request, result)
