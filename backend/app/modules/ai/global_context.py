"""Rank the library locally. Only the previewed excerpts may leave the device."""

from heapq import nsmallest
import re

from sqlalchemy import select

from app.modules.projects.schema import project_links, projects
from app.modules.tasks import dates
from app.modules.tasks.schema import task_links, tasks
from . import global_extras, materials, retrieval, sources
from .periods import DAY, window

NOTE_LIMIT, TASK_LIMIT, PROJECT_LIMIT, EXTRA_LIMIT = 24, 80, 16, 8
SOURCE_LIMIT = NOTE_LIMIT + TASK_LIMIT + PROJECT_LIMIT + EXTRA_LIMIT
INSTRUCTIONS = (
    "本轮为全局依据。用context_summary中的资料库日期、时区和查询区间解释相对时间，"
    "跨笔记、任务、项目和其他来源整合。以任务状态、计划和起止时间为准，"
    "不要把笔记修改日当作截止日。按项目关联汇总进度、风险与下一步，区分原文与建议。"
    "列清单时逐项列出符合问题的任务及日期，不漏项，笔记中未转任务的待办另列，避免重复。"
    "任务数为零时明确说明该范围无匹配任务。已读取数小于可用数时说明覆盖范围，不声称完整。"
    "任务和项目已在evidence中，可直接引用它们的E编号，无需使用笔记工具查找。"
    "有task_summary时，按指定区间和本地统计总数回答，不从片段重新计数。"
    "总结时先给结论和关键数字，再按主题提炼进展与下一步。合并相似事项，不重复标题或枚举编号和后缀。"
    "只有明确要求清单才逐项罗列。"
)


def task_in_period(task, period, zone, summary, interval=None):
    view, start, end = period
    if summary:
        event = task["cancelled_at"] or task["completed_at"]
        if event:
            return start <= dates.local(event, zone).date() < end
    times = dates.bounds(task, zone)
    if summary and task["plan_kind"] == "none" and not any(times):
        return start <= dates.local(task["created_at"], zone).date() < end
    return (interval or dates.Window(start, end, zone, view)).matches(task, times)


def _mentioned(name, question, project_intent, today):
    # A project called “计划” or “本周” must not narrow a general calendar question.
    return name in question and (
        project_intent or (
            len(name) >= 2 and not window(name, today)
            and name not in {"待办", "计划", "任务", "最近", "工作", "状态"}
        )
    )


def collect(tx, cmd, note_query, terms):
    question = retrieval.norm(cmd.question)
    clock, period, projects_enabled, extras = global_extras.read_context(tx, question, EXTRA_LIMIT)
    today, zone = clock.today, clock.timezone
    if cmd.workflow == "weekly" and not period:
        # Extra modules keep their own default windows when the question has no dates.
        period = window("本周", today)
    context = dict(today=str(today), timezone=zone)
    interval = None
    if period:
        view, start, end = period
        interval = dates.Window(start, end, zone, view)
        context.update(range_start=str(start), range_end=str(end - DAY))
    recent = bool(re.search(r"近期|最近|近况|近来|这几天|近一周|这段时间", question))
    pending = bool(re.search(r"待办|未完|没做|要做|要办|未做|未处理|todo|pending", question))
    pending = pending and not re.search(r"已完成|已取消|完成了|完成的待办|完成情况", question)
    summary = (
        recent
        or cmd.workflow == "weekly"
        or bool(re.search(r"概览|状态|复盘|回顾|总结|进度|全局", question))
    )
    task_intent = pending or bool(
        re.search(r"任务|计划|安排|日程|截止|逾期|事项|规划|工作|tasks?", question)
    )
    project_intent = bool(re.search(r"项目|领域|project", question))
    task_summary = bool(summary and re.search(r"任务|待办|事项|tasks?", question))
    tasks_only = task_summary and not re.search(r"笔记|日记|速记|项目|领域|关联|全局", question)
    link = project_links.c
    current = link.library_id == tx.lid
    area_ids = {
        e["source_id"]
        for e in extras
        if e["source_kind"] == "area" and retrieval.norm(e["title"]) in question
    }
    named, names, children = set(), set(), {}
    has_projects = False
    if projects_enabled and area_ids:
        named.update(tx.conn.scalars(select(link.target_id).where(
            current, link.kind == "project", link.owner_id.in_(area_ids)
        )))
    if projects_enabled:
        headers = materials.project_query(tx.lid).with_only_columns(
            projects.c.id, projects.c.title, projects.c.parent_id)
        with tx.conn.execute(headers.execution_options(yield_per=256)) as rows:
            for id, title, parent in rows:
                has_projects = True
                if parent:
                    children.setdefault(parent, []).append(id)
                name = retrieval.norm(title)
                if _mentioned(name, question, project_intent, today) or id in named:
                    named.add(id)
                    names.add(name)
    # Include nested projects, not just the root's direct members.
    family, pending_projects = set(), list(named)
    while pending_projects:
        parent = pending_projects.pop()
        if parent not in family:
            family.add(parent)
            pending_projects.extend(children.get(parent, ()))
    owners = family | area_ids

    def targets(parents):
        if not projects_enabled or not parents:
            return []
        return [select(link.target_id).where(current, link.owner_id.in_(parents))]

    stats = dict(total=0, completed=0, cancelled=0, pending=0)

    def ranked_tasks():
        c = tasks.c
        query = sources.current_tasks(tx).with_only_columns(
            c.id, c.title, c.description, c.revision, c.priority, c.status, c.created_at, c.updated_at,
            c.cancelled_at, c.completed_at, c.start_date, c.start_utc, c.end_utc, c.due_date,
            c.plan_kind, c.plan_start)
        query = sources.mark_links(query, c.id, targets(owners))
        if pending:
            query = query.where(c.completed_at.is_(None), c.cancelled_at.is_(None))
        with tx.conn.execute(query.execution_options(yield_per=64)) as result:
            for t in result.mappings():
                if period and not task_in_period(t, period, zone, task_summary, interval):
                    continue
                linked = t["linked"]
                if owners and not linked:
                    title, body = t["title"], t["description"]
                    # An ASCII suffix cannot form a new combining sequence or close a Han gap.
                    text = (retrieval.norm(title) + body.casefold() if body.isascii()
                            else retrieval.norm(title + body))
                    if not any(name in text for name in names):
                        continue
                score = retrieval.rank(t, terms, t["description"])
                if not (task_intent or summary or (period and not extras) or linked or score):
                    continue
                stats["total"] += 1
                if task_summary:
                    stats["cancelled" if t["cancelled_at"] else "completed" if t["completed_at"] else "pending"] += 1
                yield not linked, -score, -t["updated_at"].timestamp(), t["id"], t

    selected_tasks = [row[-1] for row in nsmallest(TASK_LIMIT, ranked_tasks())]
    if task_summary:
        context["task_summary"] = stats
    task_ids = {t["id"] for t in selected_tasks}
    project_count = 0

    def ranked_projects():
        nonlocal project_count
        if tasks_only or not has_projects:
            return
        query = materials.project_query(tx.lid)
        pid = projects.c.id
        matches = []
        if task_ids:
            matches.append(select(link.owner_id.label("target_id")).where(
                current, link.kind == "task", link.target_id.in_(task_ids)
            ))
        query = sources.mark_links(query, pid, matches)
        if owners:
            # A named scope includes the whole family and any project sharing a chosen task.
            query = query.where(pid.in_(family) | query.selected_columns.linked)
        with tx.conn.execute(query.execution_options(yield_per=16)) as result:
            for p in result.mappings():
                linked = bool(owners) or p["linked"]
                score = retrieval.rank(p, terms, p["description"] + p["next_step"])
                if linked or project_intent or summary or score:
                    project_count += 1
                    yield p["id"] not in named, not linked, -score, -p["updated_at"].timestamp(), p["id"], p

    # Keep the ID order of an explicit project selection, independent of ranking.
    selected_projects = sorted((row[-1] for row in nsmallest(PROJECT_LIMIT, ranked_projects())),
                               key=lambda p: p["id"])
    project_ids = {p["id"] for p in selected_projects}
    chosen = project_ids | {e["source_id"] for e in extras}
    memberships = {}
    for parent in chosen:
        for child in children.get(parent, ()):
            memberships.setdefault(child, set()).add(parent)
    context.update(
        tasks_read=len(selected_tasks),
        tasks_available=stats["total"],
        projects_read=len(selected_projects),
        projects_available=project_count,
        extras_read=len(extras), notes_available=0,
    )
    members = sources.member_headers(tx, note_query) if tasks_only else {}

    def ranked_notes():
        links = targets(owners | chosen)
        if task_ids:
            links.append(select(task_links.c.note_id.label("target_id")).where(
                task_links.c.task_id.in_(task_ids), task_links.c.is_broken.is_(False)
            ))
        for n in sources.global_notes(tx, note_query, members, links):
            key = n["id"]
            score = retrieval.rank(n, terms)
            linked = n["linked"] or key in memberships
            todo = pending and bool(re.search(r"(?m)^\s*[-*+] \[ \]", n["markdown"]))
            in_period = period and n["period_start"] and start <= n["period_start"] < end
            updated = dates.local(n["updated_at"], zone).date() if period or recent else None
            timely = (period and start <= updated < end) or (
                recent and today - 6 * DAY <= updated <= today
            )
            if linked or score or todo or in_period or (summary and not owners and (timely or not period)):
                context["notes_available"] += 1
                yield (not linked, not (in_period or todo), not timely,
                       -score, -n["updated_at"].timestamp(), key, n)

    selected = [] if tasks_only else [row[-1] for row in nsmallest(NOTE_LIMIT, ranked_notes())]
    # Retain exact owner lists only for the bounded set of evidence rows.
    visible = task_ids | project_ids | {n["id"] for n in selected}
    if projects_enabled and chosen and visible:
        for target, owner in tx.conn.execute(select(link.target_id, link.owner_id).where(
            current, link.owner_id.in_(chosen), link.target_id.in_(visible)
        )):
            memberships.setdefault(target, set()).add(owner)

    project_sources = []
    for project in selected_projects:
        e = materials.project_source(project)
        stages = project["milestones"]
        if stages:
            e["metadata_json"]["milestone_count"] = len(stages)
            for stage in stages[:20]:
                label = "已完成" if stage["done"] else "待完成"
                e["excerpt"] += (
                    f"\n里程碑：{stage['title']}（{label}，{stage['date'] or '未安排'}）"
                )
            if len(stages) > 20:
                e["metadata_json"]["partial"] = True
        e["metadata_json"]["parent_ids"] = sorted(memberships.get(e["source_id"], ()))
        project_sources.append(e)
    task_sources = []
    for t in selected_tasks:
        start_at, end_at = dates.endpoint(t, "start", zone), dates.endpoint(t, "end", zone)
        plan = {"day": "日", "week": "周", "month": "月", "year": "年"}.get(t["plan_kind"])
        state = "已取消" if t["cancelled_at"] else "已完成" if t["completed_at"] else "未完成"
        lines = [f"事项：{t['title']}", f"状态：{state}"]
        event = t["cancelled_at"] or t["completed_at"]
        if event:
            lines.append(f"{state}日期：{dates.local(event, zone).date()}")
        elif not plan and not (start_at or end_at):
            lines.append(f"创建日期：{dates.local(t['created_at'], zone).date()}")
        if plan:
            lines.append(f"{plan}计划：{t['plan_start']}")
        if start_at:
            lines.append(f"开始：{start_at}")
        if end_at:
            lines.append(f"截止：{end_at}")
        if t["description"]:
            lines.append("说明：" + t["description"][:500])
        item = sources.task_source(t, excerpt="\n".join(lines), limit=500)
        item["metadata_json"].update(
            status=t["status"],
            priority=t["priority"],
            start=start_at,
            end=end_at,
            plan_start=str(t["plan_start"]) if plan else None,
            owner_ids=sorted(memberships.get(t["id"], ())),
        )
        task_sources.append(item)
    if recent and not period:
        context["recent_start"] = str(today - 6 * DAY)
    if pending:
        context["task_filter"] = "未完成且未取消"
    evidence = task_sources + project_sources + extras
    metadata = {}
    for n in selected:
        key = n["id"]
        if n["period_start"]:
            metadata[key] = dict(period=n["period"], period_start=str(n["period_start"]))
        if key in memberships:
            metadata.setdefault(key, {})["owner_ids"] = sorted(memberships[key])
    return members, selected, evidence, context, metadata


def complete_list(question, context, evidence, result):
    """Keep a straightforward calendar list complete even if the model only summarized it."""
    if not context.get("task_filter") or len(question) > 100:
        return
    # Never append unrelated tasks to a filtered question (e.g. a particular project).
    qualifier = re.sub(
        r"请|帮我|给我|查看|列出|列一下|显示|查询|看看|我|的|所有|全部|本周|这周|本月|今天|明天|下周|上周|下月|这个星期|这星期|待办|事项|任务|要做|未完成|清单|还有哪些|都有哪些|有哪些|哪些|有什么|[?。!，、\s]",
        "",
        retrieval.norm(question),
    )
    if qualifier:
        return
    items = [e for e in evidence if e["source_kind"] == "task"]
    ids = set(result["citations"])
    if not ids:
        result["answer"] = ""
    missing = [e for e in items if e["title"] not in result["answer"]]
    result["citations"].extend(e["evidence_id"] for e in items if e["evidence_id"] not in ids)
    if not items and not ids:
        return "计划与待办中没有找到此范围内未完成且未取消的任务。"
    if missing:
        lines = []
        for e in missing:
            meta = e["metadata_json"]
            when = meta["end"] or meta["start"] or meta["plan_start"] or "未安排日期"
            lines.append(f"- {e['title']}（{when}）")
        label = "待办清单" if not result["answer"] else "计划页核对清单"
        result["answer"] += ("\n\n" if result["answer"] else "") + label + "\n" + "\n".join(lines)
    if context["tasks_available"] > len(items):
        result["answer"] += (
            f"\n\n共匹配 {context['tasks_available']} 项，本次读取 {len(items)} 项。请缩小日期范围查看其余任务。"
        )
