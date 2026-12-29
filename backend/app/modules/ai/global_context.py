"""Rank the library locally. Only the previewed excerpts may leave the device."""

from calendar import monthrange
from datetime import date, timedelta
from heapq import nsmallest
import re

from sqlalchemy import select

from app.modules import features
from app.modules.captures.schema import period_bindings
from app.modules.projects.schema import project_links
from app.modules.tasks import dates
from app.modules.tasks.schema import task_links
from . import materials, retrieval, sources

NOTE_LIMIT, TASK_LIMIT, PROJECT_LIMIT, EXTRA_LIMIT = 24, 80, 16, 8
SOURCE_LIMIT = NOTE_LIMIT + TASK_LIMIT + PROJECT_LIMIT + EXTRA_LIMIT
DAY = timedelta(days=1)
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


def rolling_window(text, today):
    match = re.search(
        r"(?:最近|过去|近|此前)\s*(\d{1,4}|十二|[一两二三四五六七八九十半])\s*个?\s*(天|日|周|星期|月|年)",
        text,
    )
    if not match:
        return None
    number, unit = match.groups()
    if number == "半" and unit == "年":
        number, unit = "6", "月"
    units = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
             "七": 7, "八": 8, "九": 9, "十": 10, "十二": 12}
    size = int(number) if number.isdecimal() else units.get(number, 0)
    if not size:
        return None
    # Include today and exclude the corresponding date in the previous period.
    if unit in ("年", "月"):
        months = size * (12 if unit == "年" else 1)
        year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
        if year < 1:
            return None
        before = date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))
    else:
        before = today - size * (7 if unit in ("周", "星期") else 1) * DAY
    return "rolling", before + DAY, today + DAY


def window(question, today):
    text = retrieval.norm(question)
    if rolling := rolling_window(text, today):
        return rolling
    for offset, label in enumerate(("昨天", "今天", "明天", "后天"), -1):
        if label in text:
            first = today + offset * DAY
            return "day", first, first + DAY
    match = re.search(r"(上|本|这|下|当)(?:个)?(星期|礼拜|周|月|年)|去年|今年|明年|this week", text)
    if match:
        label = match[0]
        delta = -1 if label[0] in "上去" else 1 if label[0] in "下明" else 0
        if label.endswith("月"):
            year, month = divmod(today.year * 12 + today.month - 1 + delta, 12)
            view, first = "month", date(year, month + 1, 1)
        elif label.endswith("年"):
            view, first = "year", date(today.year + delta, 1, 1)
        else:
            view, first = "week", dates.first_day("week", today) + DAY * (7 * delta)
        return view, *dates.period(view, first)
    match = re.search(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)", text)
    if match:
        try:
            first = date.fromisoformat(match[1])
            if 1000 <= first.year < 9999:
                return "day", first, first + DAY
        except ValueError:
            pass
    return None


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


def collect(tx, cmd, notes, terms):
    from . import global_extras

    clock = dates.Clock.read(tx.conn, tx.library)
    today, zone = clock.today, clock.timezone
    question = retrieval.norm(cmd.question)
    period = window(question, today)
    if cmd.workflow == "weekly" and not period:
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
    settings = features.local(tx.conn, tx.library)
    extras = global_extras.evidence(tx, cmd.question, today, limit=EXTRA_LIMIT)
    projects, links = [], []
    if settings["projects_enabled"]["value"]:
        projects = list(tx.conn.execute(materials.project_query(tx)).mappings())
        links = list(
            tx.conn.execute(
                select(project_links).where(project_links.c.library_id == tx.lid)
            ).mappings()
        )
    area_ids = {
        e["source_id"]
        for e in extras
        if e["source_kind"] == "area" and retrieval.norm(e["title"]) in question
    }
    # A project called “计划” or “本周” must not narrow a general calendar question.
    named = {
        p["id"]
        for p in projects
        if (name := retrieval.norm(p["title"])) in question
        and (
            project_intent
            or (
                len(name) >= 2
                and not window(name, today)
                and name not in {"待办", "计划", "任务", "最近", "工作", "状态"}
            )
        )
    }
    named.update(
        link["target_id"]
        for link in links
        if link["owner_id"] in area_ids and link["kind"] == "project"
    )
    # Include nested projects, not just the root's direct members.
    family = named.copy()
    while children := {p["id"] for p in projects if p["parent_id"] in family} - family:
        family.update(children)
    owners = family | area_ids
    related = {link["target_id"] for link in links if link["owner_id"] in owners}
    query = sources.task_query(tx, {"kind": "all"}, ())
    rows = []
    names = [retrieval.norm(p["title"]) for p in projects if p["id"] in named]
    for t in tx.conn.execute(query).mappings():
        if pending and (t["completed_at"] or t["cancelled_at"]):
            continue
        if period and not task_in_period(t, period, zone, task_summary, interval):
            continue
        score = retrieval.score(t["title"], terms) * 4 + retrieval.score(t["description"], terms)
        linked = t["id"] in related
        if (
            owners
            and not linked
            and not any(name in retrieval.norm(t["title"] + t["description"]) for name in names)
        ):
            continue
        if not (task_intent or summary or (period and not extras) or linked or score):
            continue
        rows.append((linked, score, t))
    rows.sort(key=lambda x: (not x[0], -x[1], -x[2]["updated_at"].timestamp(), x[2]["id"]))
    if task_summary:
        cancelled = sum(bool(t["cancelled_at"]) for _, _, t in rows)
        completed = sum(bool(t["completed_at"] and not t["cancelled_at"]) for _, _, t in rows)
        context["task_summary"] = dict(total=len(rows), completed=completed, cancelled=cancelled,
                                       pending=len(rows) - completed - cancelled)
    tasks = [t for _, _, t in rows[:TASK_LIMIT]]
    task_ids = {t["id"] for t in tasks}
    task_projects = {
        link["owner_id"]
        for link in links
        if link["kind"] == "task" and link["target_id"] in task_ids
    }
    ranked_projects = []
    for p in (() if tasks_only else projects):
        score = retrieval.score(p["title"], terms) * 4 + retrieval.score(
            p["description"] + p["next_step"], terms
        )
        if p["id"] not in family | task_projects and (
            owners or not (project_intent or summary or score)
        ):
            continue
        ranked_projects.append(
            (
                p["id"] not in named,
                p["id"] not in family | task_projects,
                -score,
                -p["updated_at"].timestamp(),
                p["id"],
            )
        )
    project_ids = [row[-1] for row in sorted(ranked_projects)[:PROJECT_LIMIT]]
    project_sources = materials.project_evidence(tx, project_ids)
    chosen = {e["source_id"] for e in project_sources} | {e["source_id"] for e in extras}
    memberships = {}
    for link in links:
        if link["owner_id"] in chosen:
            memberships.setdefault(link["target_id"], set()).add(link["owner_id"])
    for p in projects:
        if p["parent_id"] in chosen:
            memberships.setdefault(p["id"], set()).add(p["parent_id"])
    project_map = {p["id"]: p for p in projects}
    for e in project_sources:
        project = project_map[e["source_id"]]
        if project["milestones"]:
            stages = project["milestones"]
            e["metadata_json"]["milestone_count"] = len(stages)
            for stage in stages[:20]:
                label = "已完成" if stage["done"] else "待完成"
                e["excerpt"] += (
                    f"\n里程碑：{stage['title']}（{label}，{stage['date'] or '未安排'}）"
                )
            if len(stages) > 20:
                e["metadata_json"]["partial"] = True
        e["metadata_json"]["parent_ids"] = sorted(memberships.get(e["source_id"], ()))
    task_sources = []
    for t in tasks:
        item = sources.task_source(t, limit=500)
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
        item["excerpt"] = "\n".join(lines)
        item["metadata_json"].update(
            status=t["status"],
            priority=t["priority"],
            start=start_at,
            end=end_at,
            plan_start=str(t["plan_start"]) if plan else None,
            owner_ids=sorted(memberships.get(t["id"], ())),
        )
        task_sources.append(item)
    context.update(
        tasks_read=len(tasks),
        tasks_available=len(rows),
        projects_read=len(project_sources),
        projects_available=len(ranked_projects),
        extras_read=len(extras),
    )
    if recent and not period:
        context["recent_start"] = str(today - 6 * DAY)
    if pending:
        context["task_filter"] = "未完成且未取消"
    if tasks_only:
        context["notes_available"] = 0
        return [], task_sources + project_sources + extras, context, {}
    linked_notes = (
        set(
            tx.conn.scalars(
                select(task_links.c.note_id).where(
                    task_links.c.task_id.in_(task_ids), task_links.c.is_broken.is_(False)
                )
            )
        )
        if task_ids
        else set()
    )
    bindings = {
        b["note_id"]: b
        for b in tx.conn.execute(
            select(period_bindings).where(period_bindings.c.library_id == tx.lid)
        ).mappings()
    }
    context["notes_available"] = 0

    def ranked_notes():
        for n in notes:
            key = n["id"]
            score = retrieval.rank(n, terms)
            linked = key in related or key in linked_notes or key in memberships
            todo = pending and bool(re.search(r"(?m)^\s*[-*+] \[ \]", n["markdown"]))
            binding = bindings.get(key)
            in_period = period and binding and start <= binding["day_key"] < end
            updated = dates.local(n["updated_at"], zone).date()
            timely = (period and start <= updated < end) or (
                recent and today - 6 * DAY <= updated <= today
            )
            if linked or score or todo or in_period or (summary and not owners and (timely or not period)):
                context["notes_available"] += 1
                yield (not linked, not (in_period or todo), not timely,
                       -score, -n["updated_at"].timestamp(), key, n)

    selected = [row[-1] for row in nsmallest(NOTE_LIMIT, ranked_notes())]
    metadata = {}
    for n in selected:
        key = n["id"]
        if binding := bindings.get(key):
            metadata[key] = dict(period=binding["kind"], period_start=str(binding["day_key"]))
        if key in memberships:
            metadata.setdefault(key, {})["owner_ids"] = sorted(memberships[key])
    return selected, task_sources + project_sources + extras, context, metadata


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
