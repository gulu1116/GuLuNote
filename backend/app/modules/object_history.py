"""Read only verified business facts, under the object's current read guard."""
from fastapi import Request
from sqlalchemy import func, select
from app.core.types import iso
from app.infrastructure import lan_scope
from app.infrastructure.pagination import query_page
from app.infrastructure.schema import events, heads, readable_epoch
from app.http import response
from app.modules.notes.service import checked_revisions
from app.modules.tasks.read import find
from app.modules.tasks.schema import tasks as task_rows


def boundaries(conn, query, page, cursor):
    """Use the complete page or ask MySQL for just the ends and discontinuities."""
    if not cursor and not page["has_more"]:
        facts = (row for row in page["items"] if row["after_revision"] is not None)
        prior = 0
        # Match CHAR(36) ascii_bin, including older unpadded IDs.
        for row in sorted(facts, key=lambda r: (r["after_revision"], r["id"].ljust(36))):
            yield prior, row["before_revision"], row["after_revision"], row["effective_at"]
            prior = row["after_revision"]
        return

    # 修订缺口不能从同步记录或更新时间推断。未启用事件的旧对象也有缺口。
    c = events.c
    order = (c.after_revision, c.id)
    seq = query.with_only_columns(
        c.before_revision, c.after_revision, c.id, c.effective_at,
        func.lag(c.after_revision).over(order_by=order).label("prev"),
        func.lead(c.after_revision).over(order_by=order).label("following"),
    ).where(c.after_revision.is_not(None)).subquery().c
    rows = select(seq.prev, seq.before_revision, seq.after_revision, seq.effective_at).where(
        seq.prev.is_(None) | seq.following.is_(None) | (seq.prev != func.coalesce(seq.before_revision, 0))
    ).order_by(seq.after_revision, seq.id)
    yield from conn.execute(rows)


def coverage(rows, revision):
    gaps, last, start = [], 0, None
    for prior, before, last, stamp in rows:
        if (prior or 0) != (before or 0):
            gaps.append(dict(after_revision=str(prior or 0), through_revision=str(before)))
        if start is None:
            start = iso(stamp)
    if last != revision:
        gaps.append(dict(after_revision=str(last), through_revision=str(revision)))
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
        with db.read_library(snapshot=True) as (conn, lib):
            if kind == "note":
                [revision] = checked_revisions(conn, lib["id"], [id])
            else:
                revision = find(conn, lib["id"], id, task_rows.c.revision)["revision"]
            auth = conn.scalar(select(heads.c.authorization_version).where(
                heads.c.library_id == lib["id"]))
            key = lan_scope.session_key(db.config.root)
            binding = ["events", lib["id"], lib["epoch"], auth, kind, id, revision]
            query = select(events).where(
                readable_epoch(events, lib), events.c.entity_type == kind, events.c.entity_id == id
            )
            page = query_page(conn, query.order_by(events.c.effective_at.desc(), events.c.id.desc()),
                              cursor, limit, binding, key)
            page.update(coverage(boundaries(conn, query, page, cursor), revision))
            page["items"] = [public(item) for item in page["items"]]
            return response(request, page)

    @app.get("/api/v1/notes/{id}/events")
    def notes(id: str, request: Request, cursor: str | None = None, limit: int = 30):
        return listing(request, "note", id, cursor, limit)

    @app.get("/api/v1/tasks/{id}/events")
    def tasks(id: str, request: Request, cursor: str | None = None, limit: int = 30):
        return listing(request, "task", id, cursor, limit)
