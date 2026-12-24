"""Read only verified business facts, under the object's current read guard."""
from fastapi import Request
from sqlalchemy import select
from app.core.types import iso
from app.infrastructure import lan_scope
from app.infrastructure.pagination import query_page
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.schema import events, heads
from app.main import response
from app.modules.ai.history import readable
from app.modules.notes.service import get
from app.modules.tasks.service import find


def coverage(conn, query, revision):
    # 修订缺口不能从同步记录或更新时间推断。未启用事件的旧对象也有缺口。
    rows = query.with_only_columns(
        events.c.before_revision, events.c.after_revision, events.c.effective_at
    ).order_by(events.c.after_revision, events.c.id)
    gaps, previous, start = [], 0, None
    for before, after, stamp in conn.execute(rows):
        if after is None:
            continue
        if previous != (before or 0):
            gaps.append(dict(after_revision=str(previous), through_revision=str(before)))
        previous = after
        if start is None:
            start = iso(stamp)
    if previous != revision:
        gaps.append(dict(after_revision=str(previous), through_revision=str(revision)))
    return dict(coverage_start=start, gaps=gaps)


def public(event):
    item = dict(event)
    for key in ("effective_at", "occurred_at"):
        item[key] = iso(item[key])
    for key in ("library_day", "due_date", "before_revision", "after_revision"):
        if item[key] is not None:
            item[key] = str(item[key])
    return item


def register(app):
    db = app.state.db

    def listing(request, kind, id, cursor, limit):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            lib = db.identity(conn)
            row = (get if kind == "note" else find)(conn, lib["id"], id)
            auth = conn.scalar(select(heads.c.authorization_version).where(
                heads.c.library_id == lib["id"]))
            key = lan_scope.scoped(session_secret(db.config.root), lan_scope.opening.get())
            binding = ["events", lib["id"], lib["epoch"], auth, kind, id, row["revision"]]
            query = select(events).where(readable(events, lib), events.c.entity_type == kind,
                                         events.c.entity_id == id)
            page = query_page(conn, query.order_by(events.c.effective_at.desc(), events.c.id.desc()),
                              cursor, limit, binding, key)
            page["items"] = [public(item) for item in page["items"]]
            page.update(coverage(conn, query, row["revision"]))
            return response(request, page)

    @app.get("/api/v1/notes/{id}/events")
    def notes(id: str, request: Request, cursor: str | None = None, limit: int = 30):
        return listing(request, "note", id, cursor, limit)

    @app.get("/api/v1/tasks/{id}/events")
    def tasks(id: str, request: Request, cursor: str | None = None, limit: int = 30):
        return listing(request, "task", id, cursor, limit)
