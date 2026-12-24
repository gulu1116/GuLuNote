"""Local-only source lookup and project evidence. Never traverse project links."""

from types import SimpleNamespace
from typing import Literal

from fastapi import Query, Request
from sqlalchemy import func, select

from app.core.errors import require
from app.core.types import digest
from app.main import response
from app.modules import features
from app.modules.notes.schema import notes
from app.modules.projects.schema import projects
from app.modules.tasks.schema import tasks
from . import sources


def project_query(tx):
    require(
        features.read(tx.conn, tx.library)[0]["projects_enabled"]["value"],
        "FEATURE_DISABLED",
        "项目已停用，请重新选择资料",
        403,
    )
    return select(projects).where(projects.c.library_id == tx.lid)


def project_evidence(tx, ids):
    if not ids:
        return []
    rows = (
        tx.conn.execute(project_query(tx).where(projects.c.id.in_(ids)).order_by(projects.c.id))
        .mappings()
        .all()
    )
    require(len(rows) == len(ids), "SOURCES_CHANGED", "所选项目已变化，请重新选择")
    result = []
    labels = {
        "Doing": "进行中",
        "Todo": "待开始",
        "Paused": "已暂停",
        "Done": "已完成",
        "Cancelled": "已取消",
    }
    for p in rows:
        text = (
            f"项目：{p['title']}\n状态：{labels.get(p['status'], p['status'])}"
            f"\n开始：{p['start_date'] or '未安排'}\n截止：{p['end_date'] or '未安排'}"
            f"\n下一步：{p['next_step'] or '未填写'}\n说明：{p['description'][:2000]}"
        )
        result.append(
            dict(
                note_id=None,
                source_kind="project",
                source_id=p["id"],
                source_revision=p["revision"],
                content_hash=digest([p["id"], str(p["revision"]), text]),
                title=p["title"],
                path_json=["项目"],
                metadata_json={"partial": len(p["description"]) > 2000},
                anchor="",
                state="active",
                excerpt=text,
            )
        )
    return result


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
                        select(projects).where(projects.c.library_id == tx.lid),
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
