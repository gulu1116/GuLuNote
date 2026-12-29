"""Local-only source lookup. Never traverse project links."""

from types import SimpleNamespace
from typing import Literal

from fastapi import Query, Request
from sqlalchemy import func

from app.core.errors import require
from app.http import response
from app.modules import features
from app.modules.notes.schema import notes
from app.modules.projects.schema import projects
from app.modules.tasks.schema import tasks
from . import materials, sources


def register(app):
    @app.get("/api/v1/ai/materials")
    def lookup(
        request: Request,
        q: str = Query("", max_length=120),
        kind: Literal["all", "note", "task", "project"] = "all",
        ids: list[str] = Query([], max_length=8),
        include_archived: bool = False,
    ):
        db = app.state.db
        with db.engine.connect() as conn:
            lib = db.identity(conn)
            tx = SimpleNamespace(library=lib, lid=lib["id"], conn=conn)
            settings, state = features.read(conn, lib)
            require(state["ai"], "FEATURE_DISABLED", "请先开启 AI 问答", 403)
            scope = dict(kind="all", include_archived=include_archived)
            choices = [
                ("note", sources.eligible(tx, scope), notes, notes.c.markdown),
                ("task", sources.task_query(tx, scope, []), tasks, tasks.c.description),
            ]
            if settings["projects_enabled"]["value"]:
                choices.append(
                    (
                        "project",
                        materials.project_query(tx.lid),
                        projects,
                        func.concat(projects.c.next_step, " ", projects.c.description),
                    )
                )
            results = []
            word = q.strip().lower()
            for name, query, table, body in choices:
                if kind not in ("all", name):
                    continue
                c = table.c
                if ids:
                    query = query.where(c.id.in_(ids))
                start = 1
                if word:
                    title = func.lower(c.title).contains(word, autoescape=True)
                    position = func.locate(word, func.lower(body))
                    query = query.where(title | (position > 0)).order_by(title.desc())
                    start = func.greatest(1, position - 28)
                query = query.with_only_columns(c.id, c.title, func.substr(body, start, 96))
                for id, title, excerpt in conn.execute(
                    query.order_by(c.updated_at.desc(), c.id).limit(12 if kind == "all" else 40)
                ):
                    results.append(dict(kind=name, id=id, title=title, excerpt=excerpt))
        return response(
            request, dict(items=results, projects=settings["projects_enabled"]["value"])
        )
