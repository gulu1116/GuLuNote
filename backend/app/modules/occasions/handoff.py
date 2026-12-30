"""本地提议，复用已有分析结果和复选框转化。此模块不发起模型调用。"""

from datetime import date
from fastapi import Request
from pydantic import Field
from sqlalchemy import select
from app.core.errors import require
from app.core.types import Id, Input, Expected, digest, name_parts
from app.infrastructure.edit import check
from app.infrastructure.uow import locked_library
from app.http import response, write_command
from app.modules import features
from app.modules.ai import actions
from app.modules.ai.commands import ActionInput
from app.modules.ai.history import grouped_citations, readable
from app.modules.ai.schema import requests, citations
from app.modules.captures import inline, conversion
from app.modules.notes.document_parser import TEMPLATES, checkboxes
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as note_table
from app.modules.catalog.queries import blocked_folders
from app.modules.projects import relations
from app.modules.projects.schema import projects
from app.modules.tasks.schema import tasks


class Choice(Input):
    key: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=512)
    plan_date: date | None = None
    project_id: Id | None = None


class Apply(Expected):
    choices: list[Choice] = Field(min_length=1, max_length=20)


def saved_analysis(tx, row):
    # 只复用完全限定在当前笔记且版本相符的既有证据。多来源结果不扩展授权。
    q = (
        select(requests.c.id, requests.c.result_json, requests.c.scope_json)
        .where(
            requests.c.epoch == tx.epoch,
            readable(requests, tx.library),
            requests.c.state == "completed",
            requests.c.id.in_(
                select(citations.c.request_id).where(citations.c.note_id == row["id"])
            ),
        )
        .order_by(requests.c.created_at.desc())
        .limit(8)
    )
    # 先限制最近八条，再排除范围不合的请求，不用更早的分析补位。
    candidates = {
        rid: result for rid, result, scope in tx.conn.execute(q)
        if scope.get("kind") == "selected_notes" and scope.get("note_ids") == [row["id"]]
    }
    if not candidates:
        return
    c = citations.c
    sources = grouped_citations(tx.conn, candidates, c.source_kind, c.note_id,
                                c.state, c.source_revision, c.content_hash)
    for rid, result in candidates.items():
        evidence = sources[rid]
        if not evidence or not all(
            e["source_kind"] == "note"
            and e["note_id"] == row["id"]
            and e["state"] == "active"
            and e["source_revision"] == row["revision"]
            and e["content_hash"] == row["content_hash"]
            for e in evidence
        ):
            continue
        for i, item in enumerate((result or {}).get("action_items", [])[:20]):
            if item.get("quote") and item["quote"] in row["markdown"]:
                yield dict(
                    key=f"{rid}:{i}",
                    quote=item["quote"],
                    title=item["title"],
                    type="analysis",
                    request_id=rid,
                    index=i,
                    due_date=item.get("due_date"),
                )


def preview(tx, id):
    flags = features.visibility(
        tx.conn, tx.library, "handoff_enabled", "inline_todos_enabled", "projects_enabled"
    )
    require(flags["handoff_enabled"], "FEATURE_DISABLED", "Local handoff disabled", 403)
    row = notes.get(tx.conn, tx.lid, id)
    require(not row["archived_at"], "INACTIVE_NOTE", "Restore note first")
    path = inline.path_of(tx.conn, tx.lid, row["folder_id"])
    items, lines = [], {}
    if flags["inline_todos_enabled"] and not TEMPLATES.intersection(
        path.split("/")
    ):
        indexed, links = inline.indexed_lines(tx, "note", [(row, path)])
        existing = {x["line_id"]: x for x in links[row["id"]]}
        for line in indexed[row["id"]]:
            if line["checked"] or not line["excerpt"].strip():
                continue
            lines[line["line_id"]] = line
            items.append(
                dict(
                    key=line["line_id"],
                    type="checkbox",
                    quote=line["excerpt"],
                    title=line["excerpt"][:512],
                    existing=existing.get(line["line_id"]),
                    block_id=line["block_id"],
                    line_hash=line["line_hash"],
                    position=line["position"],
                )
            )
    if flags["ai_enabled"]:
        items.extend(saved_analysis(tx, row))
    options = []
    if flags["projects_enabled"]:
        options = [
            dict(id=p.id, title=p.title, revision=str(p.revision))
            for p in tx.conn.execute(
                select(projects.c.id, projects.c.title, projects.c.revision)
                .where(projects.c.library_id == tx.lid, projects.c.status.in_(("Todo", "Doing")))
                .order_by(projects.c.id)
            )
        ]
    titles = {x["title"] for x in items}
    duplicates = (
        set(
            tx.conn.scalars(
                select(tasks.c.title).where(
                    tasks.c.library_id == tx.lid,
                    tasks.c.trashed_at.is_(None),
                    tasks.c.title.in_(titles),
                )
            )
        )
        if titles
        else set()
    )
    for item in items:
        item["duplicate"] = item["title"] in duplicates
    token = tx.sign("handoff", row, [row["content_hash"], items, options])
    return row, dict(
        proof=token,
        title=row["title"],
        items=items,
        projects=options,
        library=digest(["handoff", tx.lid])[:16],
        timezone=tx.library["timezone"],
        content_hash=row["content_hash"],
    ), lines


def apply(db, tx, id, cmd):
    row, data, lines = preview(tx, id)
    check(cmd, data["proof"], cmd.expected_revision)
    offers = {item["key"]: item for item in data["items"]}
    selected = {x.key for x in cmd.choices}
    require(
        len(selected) == len(cmd.choices) and selected <= offers.keys(),
        "INVALID_INPUT",
        "Check selection",
        422,
    )
    result = []
    parsed = None
    for choice in cmd.choices:
        name_parts(choice.title, 512)
        item = offers[choice.key]
        require(not item.get("existing"), "ALREADY_CONVERTED", "Open existing target")
        already = False
        if item["type"] == "checkbox":
            if parsed is None:
                positions = {lines[k]["position"] for k in selected & lines.keys()}
                parsed = {}
                for box in checkboxes(row["markdown"]):
                    if box["position"] in positions:
                        parsed.setdefault(box["position"], box)
                        if len(parsed) == len(positions):
                            break
            line = inline.verify_line(lines[choice.key], row["revision"], parsed.get)
            tid = conversion.handoff(db, tx, row, line, choice.title, choice.plan_date)
        else:
            output = actions.create(
                tx,
                item["request_id"],
                ActionInput(
                    kind="task",
                    item_index=item["index"],
                    title=choice.title,
                    plan_date=choice.plan_date,
                    due_date=item["due_date"],
                ),
            )
            tid, already = output["id"], output["already_created"]
        if choice.project_id and not already:
            require(
                any(p["id"] == choice.project_id for p in data["projects"]),
                "PROJECT_CHANGED",
                "Review the destination",
            )
            dest = relations.subject(tx, "project", choice.project_id)
            relations.attach(tx, "project", dest["id"], "task", tid)
            relations.modify(tx, "project", dest, "link")
        result.append(dict(key=choice.key, id=tid, existing=already))
    return {"items": result}


def register(app):
    db = app.state.db

    @app.get("/api/v1/handoff")
    def choices(request: Request, q: str = ""):
        with db.read_library() as (conn, lib):
            require(
                features.setting(conn, lib, "handoff_enabled"),
                "FEATURE_DISABLED",
                "Local handoff disabled",
                403,
            )
            blocked = blocked_folders(lib["id"])
            n = note_table.c
            rows = conn.execute(
                select(n.id, n.title)
                .where(
                    n.library_id == lib["id"],
                    n.archived_at.is_(None),
                    n.state == "active",
                    n.folder_id.not_in(blocked),
                    n.title.icontains(q, autoescape=True),
                )
                .order_by(n.updated_at.desc(), n.id)
                .limit(30)
            )
            return response(request, {"items": [dict(id=r.id, title=r.title) for r in rows]})

    @app.get("/api/v1/handoff/{id}")
    def offers(request: Request, id: str):
        with locked_library(db) as tx:
            _, data, _ = preview(tx, id)
            return response(request, data)

    @app.post("/api/v1/handoff/{id}")
    def confirm(request: Request, id: str, cmd: Apply):
        return write_command(request, cmd, lambda tx: apply(db, tx, id, cmd))

    @app.post("/api/v1/handoff/{id}/copy")
    def copy(request: Request, id: str, cmd: Expected):
        # 明确点击下载或比对时才取得原文。不把原文保存在操作回执中。
        with locked_library(db) as tx:
            row, data, _ = preview(tx, id)
            require(
                (tx.lid, tx.epoch) == (cmd.library_id, cmd.library_epoch),
                "LIBRARY_EPOCH_CHANGED",
                "Refresh the library",
            )
            check(cmd, data["proof"], cmd.expected_revision)
            return response(request, dict(markdown=row["markdown"]))
