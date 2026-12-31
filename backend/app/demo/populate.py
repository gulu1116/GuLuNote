"""Seed through GuLuNote APIs with the manual service offline."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient
from app.core.types import uid
from app.main import create_app
from app.modules.features import ACTIONS
from .commands import (
    API,
    bootstrap,
    data,
    expected,
    get,
    post,
    origin,
    scope,
    prepare,
    original,
    put,
    send,
    configure,
    ask,
    drain,
)
from .shelf import build


def at(day_value, hour, minute):
    return (
        datetime.fromisoformat(day_value)
        .replace(hour=hour, minute=minute, tzinfo=now.tzinfo)
        .isoformat(timespec="minutes")
    )


def day(n):
    return str(now.date() + timedelta(days=n))


def read(path):
    return get(c, API + path)


def add(path, **fields):
    return data(post(c, path, **fields))


def project(action, **fields):
    return send(c, action, **fields)["id"]


def planner(notes):
    river_project = None
    for i, (name, goal, steps) in enumerate(
        [
            (
                "河岸慢行地图",
                "画出从旧桥到渡口的无台阶路线",
                "核对桥下坡度 标注饮水点 邀请邻居试走 印制折页",
            ),
            (
                "社区读书会",
                "让第一次参加的读者也能开口",
                "借阅短篇集 预约阅览室 写好开场问题 回访新读者",
            ),
            (
                "街角影展",
                "用一组照片呈现老街一天的变化",
                "选定固定机位 拍摄晨光 整理肖像授权 排练讲解",
            ),
            ("阳台物候历", "连续记录一季花期", "挑选观察植株 画出叶序 测量枝条 绘制花期表"),
            ("声音档案", "保留即将搬迁的集市声景", "确认采访意愿 录下开市铃 剪辑环境声 校对字幕"),
            (
                "小报改版",
                "让纸质版在黑白打印时也能读清",
                "收集读者来信 对比两个字号 校对图注 打印清样",
            ),
        ]
    ):
        area = project(
            "create",
            owner_type="area",
            title=["公共空间", "阅读交流", "摄影", "自然教育", "口述历史", "编辑室"][i],
        )
        pid = project(
            "create",
            title=name,
            area_id=area,
            description=goal,
            next_step=steps.split()[1],
            start_date=day(-7),
            end_date=day(14),
        )
        if i == 0:
            river_project = pid
        send(c, "milestone", id=pid, title=goal, end_date=day(10))
        nid = notes[i % len(notes)]
        send(c, "link", id=pid, kind="note", target_id=nid)
        for j, title in enumerate(steps.split()):
            date = day(j - 2 if i % 2 else j - 1)
            fields = dict(plan_kind="day", plan_start=date, due_date=date)
            if j == 3:
                fields = dict(
                    task_type="schedule",
                    start_at=at(date, 14, 30),
                    end_at=at(date, 15, 30),
                    reminders=[dict(anchor="start", minutes=-15)],
                )
            task = add(
                "/tasks",
                title=title,
                description=goal,
                priority=["low", "high", "normal", "normal"][j],
                note_ids=[nid],
                **fields,
            )
            send(c, "link", id=pid, target_id=task["id"])
            if j == 0:
                data(put(c, f"/tasks/{task['id']}/completion", **origin(task), completed=True))
        if not i:
            project("create", parent_id=pid, title="无障碍路线核验")
            send(c, "relation", id=task["id"], title="向印刷店索取打样纸")
    from app.modules.tasks.dates import first_day

    for kind, title in [
        ("week", "补齐本周的现场照片"),
        ("month", "完成本月访谈索引"),
        ("year", "编成年度社区年鉴"),
    ]:
        add("/tasks", title=title, plan_kind=kind, plan_start=str(first_day(kind, now.date())))
    for status, title in [
        ("Done", "旧桥资料数字化"),
        ("Paused", "冬季夜游路线"),
        ("Todo", "亲子自然课堂"),
        ("Cancelled", "露天放映会"),
    ]:
        send(c, "status", id=project("create", title=title), status=status)
    for j, status in enumerate(["cancel", "delete"]):
        task = add("/tasks", title=["改用线上直播", "丢弃过期的排版方案"][j])
        add(f"/tasks/{task['id']}/{status}", **origin(task))
    for field, title, value in [
        ("text", "观察地点", "旧桥东侧"),
        ("number", "复访次数", 3),
        ("boolean", "已核对路线", True),
    ]:
        fid = project("field", kind="note", title=title, field_type=field)
        send(c, "value", id=fid, kind="note", target_id=notes[0], value=value)

    return river_project


def journal():
    auth = scope(c)
    ideas = "桥下的指示箭头被树枝挡住了|窗边阅读区下午会反光|广场的钟声比车流更容易辨认|雨停后木椅比石凳干得快|书摊老板愿意提供旧地图|旧码头的台阶上还有水痕|给散步地图补一条阴天路线|小报的浅灰图注复印后看不清|桂花香最浓的地方离树还有几步|试读的人都先翻到末页|菜摊的秤声可以作为开场|孩子们把桥洞画成了一只眼睛".split(
        "|"
    )
    for i, idea in enumerate(ideas):
        at = now - timedelta(hours=i * 19)
        item = add(
            "/captures",
            **auth,
            capture_id=uid(),
            captured_at=at.isoformat(),
            timezone=now.tzinfo.key,
            day_key=str(at.date()),
            markdown=idea
            + "。\n\n- [ ] "
            + ["补拍现场照片", "找同伴再确认", "补一段现场录音"][i % 3],
            timeline_only=i % 2 == 1,
        )
        if i == 2:
            data(c.post(API + "/conversions", json=prepare(c, item)))
        if i == 3:
            data(
                c.patch(
                    API + "/captures/" + item["id"], json=dict(**expected(item), processed=True)
                )
            )
        if i == 11:
            data(c.post(API + "/captures/" + item["id"] + "/trash", json=expected(item)))
    for kind in ("week", "month", "quarter", "year"):
        add(f"/periods/{kind}/{day(0)}", action="open", **auth)
    for i, title in enumerate(["午后读十页书", "画一张街景速写", "睡前整理今日速记"]):
        hid = add("/habits", action="create", title=title, start_day=day(-14))["id"]
        revision = 1
        for j in range(-9, 1):
            if (j + i) % 3:
                add(
                    "/habits",
                    action="check",
                    id=hid,
                    revision=revision,
                    day=day(j),
                    done=True,
                    remark=title + "，已记入手帐。",
                )
                revision += 1
    for title, delta, mode in [
        ("读书会成立", -85, "since"),
        ("春季小展开幕", 21, "until"),
        ("河岸清洁日", 5, "until"),
    ]:
        add(
            "/occasions",
            title=title,
            target_date=day(delta),
            mode=mode,
            recurrence="yearly" if delta == 5 else "once",
        )


def extras(nid, river_project):
    path = "/notes/" + nid
    for kind, title in zip(
        ["project", "area", "note", "task"], ["策划社区活动", "长期观察", "田野笔记", "现场访谈"]
    ):
        data(
            c.post(
                API + "/templates",
                json=dict(
                    **expected(read("/templates")["proof"]),
                    action="publish",
                    kind=kind,
                    title=title,
                    body="## 目的\n\n## 现场记录\n\n- [ ] 整理发现\n- [ ] 安排回访",
                    steps=[dict(title="确定场地"), dict(title="发布邀请", offset=3)]
                    if kind == "project"
                    else [],
                ),
            )
        )
    gid = add("/resources/groups", title="本周常用")["id"]
    vid = add(
        "/resources/views",
        title="未完成工作",
        filters=dict(kind="task", layout="board", status="open"),
    )["id"]
    add("/resources/stars", kind="view", target_id=vid, group_id=gid)
    for i, (media, title, excerpt) in enumerate(
        [
            ("播客", "河边的声音", "清晨五点第一班渡轮靠岸。"),
            ("书籍", "街道与人的尺度", "先画行人停留的位置，再补建筑的轮廓。"),
            ("文章", "雨中的街市", "摊主们用长短不一的雨棚接出了一条走廊。"),
            ("视频", "桥下光影", "从早到晚，拱洞的倒影由长变短又拉长。"),
        ]
    ):
        clip = add(
            "/resources/clips",
            title=title,
            media=media,
            excerpt=excerpt,
            tags=["田野调查"],
            annotation="供河岸地图引言选材",
        )["id"]
        if i:
            add(
                "/resources/clips/" + clip,
                action=["", "reading", "read", "archive"][i],
                expected_revision="1",
            )
    add(
        "/resources/outcomes",
        title="河岸观察初稿",
        kind="fixed",
        project_id=river_project,
        note_id=nid,
        note_revision=read(path)["revision"],
        delivered=day(0),
    )
    add("/writing/" + nid, **original(c, nid), action="goal", target=1200, deadline=day(9))
    add(
        "/writing/" + nid,
        **original(c, nid),
        action="copy",
        offset=0,
        body=read(path)["markdown"][:12],
    )
    fid = add("/focus", action="start", kind="note", target_id=nid)["id"]
    add("/focus", action="stop", id=fid, revision=1)
    add(
        "/focus",
        action="correct",
        id=fid,
        revision=2,
        start=at(day(-1), 9, 0),
        end=at(day(-1), 9, 25),
        remark="整理路线草图",
    )
    for kind, layout, title in [
        ("note", "table", "笔记索引"),
        ("task", "calendar", "行动月历"),
        ("clip", "list", "阅读架"),
    ]:
        add("/resources/views", title=title, filters=dict(kind=kind, layout=layout))
    add("/ai/collections", name="本月学习笔记", filters=dict(section="study", days=30))
    add("/ai/collections", name="还有行动的笔记", filters=dict(pending_task=True))

    provider = add("/providers", display_name="本地模拟助手", kind="mock")
    for workflow, title, question in [
        ("project", "河岸复访安排", "下一次试走要核对哪些地方？"),
        ("study", "路线观察复习", "这条路线的起点、终点和核对重点是什么？"),
    ]:
        req = ask(
            c,
            "/ai/questions",
            question=question,
            mode="basic",
            workflow=workflow,
            provider_id=provider["id"],
            scope=dict(kind="selected_notes", note_ids=[nid]),
        )
        # Offline fixture response. GuLuNote validates each quotation against its own evidence.
        from unittest.mock import patch

        response = {"answer": "先核对岔路，再确认坡道能否让童车通过。", "citations": ["E1"]}
        if workflow == "study":
            response["cards"] = [
                dict(question=q, answer=a, quote=a, evidence_id="E1")
                for q, a in [
                    ("这条路线从哪里出发？", "旧桥"),
                    ("目的地在哪里？", "渡口"),
                    ("优先寻找什么位置？", "容易错过的岔路"),
                ]
            ]
        with patch("app.modules.ai.service.invoke", return_value=response):
            drain(c.app.state.db, limit=100)
        add("/ai/cards", request_id=req["request_id"], kind=workflow, title=title)
    counts = read("/maintenance/check")["counts"]
    if any(counts.values()):
        raise ValueError(counts)
    for path, key, minimum in [
        ("resources", "notes", 309),
        ("projects", "projects", 11),
        ("projects", "cards", 1),
        ("resources", "files", 3),
        ("templates", "items", 4),
        ("habits", "targets", 3),
        ("tasks", "items", 29),
        ("captures", "items", 11),
        ("trash", "items", 1),
    ]:
        count = len(read("/" + path)[key])

        if count < minimum:
            raise ValueError(path)


def populate():
    boot = bootstrap(c)
    c.headers["x-csrf-token"] = boot["csrf_token"]
    c.epoch = boot["library_epoch"]
    if read("/settings")["automation_enabled"]["value"]:
        raise RuntimeError("请先关闭自动化")
    disabled = {k: True for k in ACTIONS if not boot["capabilities"][k]}
    if disabled:
        configure(c, **disabled)
    c.headers["X-Feature-Version"] = bootstrap(c)["capabilities"]["feature_state"]["version"]
    if not read("/settings")["ai_enabled"]["value"]:
        configure(c, ai_enabled=True)
    c.headers["X-Feature-Version"] = bootstrap(c)["capabilities"]["feature_state"]["version"]
    roots = {s["code"]: s["root_folder_id"] for s in read("/sections")["items"]}

    notes = build(c, roots)

    river_project = planner(notes)

    journal()

    extras(notes[0], river_project)


def inject(cfg, url, zone):
    global c, now
    now = datetime.now(ZoneInfo(zone))
    with TestClient(create_app(cfg, management=True), base_url=url) as c:
        populate()
