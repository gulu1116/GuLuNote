"""一次一致读同时取得图表和可下钻清单，任务完成按事件发生日去重。"""

from collections import defaultdict
from datetime import timedelta
from sqlalchemy import select, func
from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.schema import events, heads, stream_dicts
from app.modules import features
from app.modules.notes.schema import notes
from app.modules.tasks.read import CALENDAR_FIELDS
from app.modules.tasks.schema import tasks
from app.modules.tasks.dates import Clock, facts, first_day
from app.modules.projects.schema import projects, areas, project_links
from app.modules.resources.schema import clips


def report_context(conn, lib):
    flags = features.local(
        conn, lib,
        "reports_enabled", "timezone", "projects_enabled", "clips_enabled",
    )
    require(flags["reports_enabled"], "FEATURE_DISABLED", "报表已停用", 403)
    return flags, Clock(flags["timezone"], now())


def week(conn, lib):
    """工作台只读取本周计数。原件可见性与报表明细一致，跨日重复编辑只计一篇。"""
    _, clock = report_context(conn, lib)
    today = clock.today
    monday = first_day("week", today)

    def counts(table, kind, action, visible):
        query = (
            select(events.c.library_day, func.count(events.c.entity_id.distinct()))
            .join_from(events, table, table.c.id == events.c.entity_id)
            .where(
                events.c.library_id == lib["id"],
                table.c.library_id == lib["id"],
                events.c.entity_type == kind,
                events.c.action == action,
                events.c.library_day.between(monday, today),
                visible,
            )
            .group_by(events.c.library_day)
            .suffix_with("WITH ROLLUP")
        )
        days = dict(conn.execute(query).all())
        total = days.pop(None, 0)  # MySQL 汇总行按整个区间去重
        return dict(total=total, days={str(day): n for day, n in days.items()})

    return dict(
        start=str(monday),
        end=str(today),
        completed=counts(tasks, "task", "complete", tasks.c.trashed_at.is_(None)),
        edited=counts(notes, "note", "save", notes.c.state == "active"),
    )


def snapshot(conn, lib, start, end):
    flags, clock = report_context(conn, lib)
    end = end or clock.today
    start = start or end - timedelta(days=6)
    require(
        1000 <= start.year and start <= end <= clock.today, "INVALID_RANGE", "请核对统计区间", 422
    )
    lid = lib["id"]
    version = select(heads.c.last_change_seq).where(heads.c.library_id == lid)
    first, version = conn.execute(
        select(func.min(events.c.library_day), version.scalar_subquery()).where(events.c.library_id == lid)
    ).one()
    groups = {"task": {}, "note": {}}
    if flags["projects_enabled"]:
        groups.update(project={}, area={})
    if flags["clips_enabled"]:
        groups["clip"] = {}

    def rows(table, *columns, where=True):
        return stream_dicts(conn, select(*columns).where(table.c.library_id == lid, where))

    def add(kind, row, state, active=True, **fields):
        groups[kind][row["id"]] = dict(
            id=row["id"], title=row["title"], status=state, active=active, **fields
        )

    for row in rows(
        tasks,
        tasks.c.id, tasks.c.title, tasks.c.status, tasks.c.completed_at,
        tasks.c.cancelled_at, tasks.c.promoted_project_id, *CALENDAR_FIELDS,
        where=tasks.c.trashed_at.is_(None),
    ):
        f = facts(row, clock)
        active = not (row["cancelled_at"] or row["promoted_project_id"])
        add("task", row, row["status"], active, overdue=f["group"] == "overdue", missed=f["missed"])
    for row in rows(
        notes,
        notes.c.id,
        notes.c.title,
        notes.c.note_type,
        notes.c.archived_at,
        where=notes.c.state == "active",
    ):
        add("note", row, row["note_type"] or "未分类", not row["archived_at"])
    if "clip" in groups:
        for row in rows(
            clips, clips.c.id, clips.c.title, clips.c.status, clips.c.archived, clips.c.derived
        ):
            add("clip", row, row["status"], not row["archived"], derived=bool(row["derived"]))
    if "project" in groups:
        for kind, table in (("project", projects), ("area", areas)):
            for row in rows(table, table.c.id, table.c.title, table.c.status):
                add(kind, row, row["status"], row["status"] not in ("Cancelled", "Archived"))
        members = defaultdict(set)
        edge = project_links.c
        for link in rows(
            project_links, edge.owner_id, edge.kind, edge.target_id,
            where=(edge.owner_type == "area") | (edge.role == "member"),
        ):
            key = link["kind"], link["target_id"]
            if groups.get(key[0], {}).get(key[1], {}).get("active"):
                members[link["owner_id"]].add(key)
        for pid, row in groups["project"].items():
            actions = [groups["task"][tid] for kind, tid in members[pid] if kind == "task"]
            row.update(total=len(actions), done=sum(t["status"] == "Done" for t in actions))
        for aid, row in groups["area"].items():
            related = members[aid].copy()
            for kind, pid in members[aid]:
                if kind == "project":
                    related.update(members[pid])
            row.update(direct=len(members[aid]), total=len(related))

    history = (
        select(
            events.c.entity_type,
            events.c.entity_id,
            events.c.action,
            events.c.library_day,
            events.c.delta["on_time"].label("on_time"),
        )
        .where(
            events.c.library_id == lid,
            events.c.library_day.between(start, end),
            events.c.entity_type.in_(groups.keys()),
            events.c.action.in_(["create", "complete", "save", "read"]),
        )
        .order_by(events.c.effective_at, events.c.after_revision)
    )
    unavailable = 0
    with conn.execute(history.execution_options(yield_per=256)) as rows:
        for kind, ident, action, day, on_time in rows:
            item = groups[kind].get(ident)
            if not item:
                unavailable += 1
                continue
            item.setdefault(action, []).append(str(day))
            if action == "complete":
                item["on_time"] = on_time
    return dict(
        start=str(start),
        end=str(end),
        timezone=clock.timezone,
        as_of=iso(clock.as_of),
        version=str(version),
        history_since=str(first) if first else None,
        unavailable=unavailable,
        groups={k: list(v.values()) for k, v in groups.items()},
    )
