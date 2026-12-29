"""Explainable local relationships; model-based comparisons remain user initiated."""

from heapq import nsmallest

from sqlalchemy import select
from fastapi import Request
from app.http import response
from app.modules.notes import service
from app.modules.notes.schema import notes
from app.modules.catalog.service import paths_for, require_folder
from . import retrieval


def related(conn, lid, id, include_archived=False):
    current = service.get(conn, lid, id)
    words = retrieval.terms(current["title"])
    # A small explicit vocabulary comes from the current content when the title is generic.
    words += retrieval.terms(current["markdown"][:4000])[:40]
    words = list(dict.fromkeys(w for w in words if len(w) >= 2))
    query = select(
        notes.c.id, notes.c.folder_id, notes.c.title, notes.c.markdown,
        notes.c.revision, notes.c.content_hash, notes.c.archived_at,
    ).where(notes.c.id != id, notes.c.state == "active")
    if not include_archived:
        query = query.where(notes.c.archived_at.is_(None))
    original = current["markdown"].strip()

    def matches(rows):
        for n in rows:
            duplicate = len(original) >= 20 and n["markdown"].strip() == original
            common = []
            if not duplicate:
                text = retrieval.norm(n["title"] + "\n" + n["markdown"])
                common = [w for w in words if w in text]
                if len(common) < 2:
                    continue
            score = retrieval.rank(n, words)
            if not duplicate and score < 12:
                continue
            # A lower-ranked match in a deleted branch must still fail the read.
            require_folder(n["folder"], n["blocked"])
            yield n, duplicate, score, common

    def order(match):
        row, duplicate, score, _ = match
        return not duplicate, -score, row["id"]

    with conn.execute(service.with_folder_status(query, lid).execution_options(yield_per=32)) as rows:
        best = nsmallest(8, matches(rows.mappings()), key=order)
    paths = paths_for(conn, lid, (row["folder"] for row, *_ in best))
    items = []
    for n, duplicate, _, common in best:
        reason = "正文相同（忽略首尾空白）" if duplicate else "共同词语：" + "、".join(
            sorted(common, key=lambda w: (-len(w), w))[:5]
        )
        items.append({
            "id": n["id"], "title": n["title"], "revision": str(n["revision"]),
            "content_hash": n["content_hash"], "path": [f["name"] for f in paths[n["folder"]]],
            "archived": bool(n["archived_at"]), "duplicate": duplicate, "reason": reason,
            "excerpt": retrieval.excerpt(n["markdown"], words, 400),
        })
    return {
        "items": items,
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
