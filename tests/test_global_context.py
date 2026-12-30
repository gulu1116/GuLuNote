import json
from datetime import date, datetime


from app.modules.ai import service
from app.modules.ai.global_context import window
from app.modules.tasks import dates
from api_client import post
from ai_commands import confirmed_post, enable, review, submit
from library_state import drain
from project_commands import send

GLOBAL = dict(kind="all", include_global=True)
API = "/api/v1/ai/"


def setup(client):
    enable(client)
    provider = post(client, "/providers", display_name="全局测试", kind="mock").json()["data"]
    return dict(provider_id=provider["id"], question="列出本周的所有待办事项")


def test_calendar_windows():
    today = date(2026, 12, 31)
    assert window("本周", today) == ("week", date(2026, 12, 28), date(2027, 1, 4))
    assert window("下个月", today) == ("month", date(2027, 1, 1), date(2027, 2, 1))
    assert window("今天", today) == ("day", today, date(2027, 1, 1))
    assert window("最近状态", today) is None


def test_followup_keeps_prior_tasks_outside_the_current_global_window(client, db, monkeypatch):
    cmd = setup(client)
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 20, 16, 1))
    first = post(client, "/tasks", title="本周校对", due_date="2026-12-23").json()["data"]
    second = post(client, "/tasks", title="下周校对", due_date="2026-12-30").json()["data"]
    body, view = review(client, **cmd, scope=GLOBAL)
    assert [e["source_id"] for e in view["sources"]] == [first["id"]]
    sent = submit(client, body)
    drain(db)
    cmd.update(question="列出下周的所有待办事项", session_id=sent["session_id"])
    _, later = review(client, **cmd, scope=GLOBAL)
    assert [e["source_id"] for e in later["sources"]] == [second["id"]]
    assert later["history_ids"] == [sent["request_id"]]


def test_weekly_list_is_complete_and_opt_in(client, db, monkeypatch):
    cmd = setup(client)
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 20, 16, 1))
    expected = set()
    for i in range(10):
        item = post(
            client, "/tasks", title=f"准备图册{i}", plan_kind="week", plan_start="2026-12-21"
        )
        expected.add(item.json()["data"]["id"])
    for day in (20, 21, 27, 28):
        item = post(client, "/tasks", title=f"核对{day}", due_date=f"2026-12-{day}")
        if day in (21, 27):
            expected.add(item.json()["data"]["id"])
    done = post(client, "/tasks", title="已结束", due_date="2026-12-23").json()["data"]
    send(client, "complete", id=done["id"])
    _, normal = review(client, scope={"kind": "all"}, **cmd)
    assert not normal["sources"]
    body, preview = review(client, scope=GLOBAL, **cmd)
    assert preview["context"]["range_start"] == "2026-12-21"
    assert preview["context"]["tasks_read"] == preview["context"]["tasks_available"] == 12
    assert {e["source_id"] for e in preview["sources"]} == expected
    calls = []

    def model(_config, _secret, messages, _kind):
        calls.append(json.loads(messages[-1]["content"]))
        return {
            "answer": "本周清单",
            "citations": [e["evidence_id"] for e in calls[-1]["evidence"]],
        }

    monkeypatch.setattr(service, "invoke", model)
    ack = submit(client, body)
    drain(db)
    result = client.get(API + "requests/" + ack["request_id"]).json()["data"]
    assert result["state"] == "completed"
    sent = calls[0]["evidence"]
    assert [(e["evidence_id"], e["title"], e["excerpt"]) for e in sent] == [
        (e["evidence_id"], e["title"], e["excerpt"]) for e in preview["sources"]
    ]
    assert all("source_id" not in e and "content_hash" not in e for e in sent)
    assert all(e["state"] == "active" for e in result["evidence"])
    assert [e["evidence_id"] for e in result["evidence"]] == [f"E{i + 1}" for i in range(12)]
    assert all(e["title"] in result["result_json"]["answer"] for e in result["evidence"])
    assert (
        confirmed_post(
            client, "/ai/questions", scope={"kind": "all"}, session_id=ack["session_id"], **cmd
        ).status_code
        == 409
    )


def test_named_project_area_and_recent_activity(client, db):
    cmd = setup(client)
    area = send(client, "create", owner_type="area", title="创作")["id"]
    pid = send(client, "create", area_id=area, title="绘本", next_step="寄样")["id"]
    child = send(client, "create", parent_id=pid, title="校对")["id"]
    tid = send(client, "link", id=child, title="确认封面")["target_id"]
    nid = send(client, "link", id=pid, kind="note", title="颜色")["target_id"]
    other = send(client, "create", title="花园")["id"]
    for text in ("列出绘本项目的情况", "分析创作领域", "分析最近状态", "分析最近计划"):
        cmd["question"] = text
        body, preview = review(client, scope=GLOBAL, **cmd)
        ids = {e["source_id"] or e["note_id"] for e in preview["sources"]}
        assert {pid, child, tid, nid} <= ids
        if "最近" not in text:
            assert other not in ids
        if "领域" in text:
            assert area in ids
        item = next(e for e in preview["sources"] if e["source_id"] == tid)
        assert item["metadata_json"]["owner_ids"] == [child]
        req = submit(client, body)
        drain(db)
        answer = client.get(API + "requests/" + req["request_id"]).json()["data"]
        assert answer["state"] == "completed"
        assert all(e["state"] == "active" for e in answer["evidence"])


def test_linked_evidence_counts_each_target_once_and_keeps_all_visible_owners(client, db, sql_calls):
    from app.core.types import uid
    from app.modules.projects.schema import project_links
    from app.modules.tasks.schema import task_links

    cmd = dict(setup(client), question="银河站项目")
    parent = send(client, "create", title="银河站")["id"]
    child = send(client, "create", parent_id=parent, title="中继")["id"]
    tid = send(client, "link", id=child, title="确认")["target_id"]
    nid = send(client, "link", id=parent, kind="note", title="进展")["target_id"]
    other = post(client, "/notes", title="无关", markdown="其他").json()["data"]
    edge = dict(owner_type="project", role="reference", library_id=other["library_id"])
    with db.engine.begin() as conn:
        conn.execute(project_links.insert(), [
            dict(edge, owner_id=child, kind="note", target_id=nid),
            dict(edge, owner_id=parent, kind="task", target_id=tid),
            dict(edge, owner_id=child, kind="note", target_id=other["id"], library_id=uid()),
        ])
        conn.execute(task_links.insert(), [
            dict(task_id=tid, note_id=nid, is_broken=False),
            dict(task_id=tid, note_id=other["id"], is_broken=True),
        ])
    _, result = review(client, scope=GLOBAL, **cmd)
    rows = result["sources"]
    assert [e["note_id"] for e in rows if e["source_kind"] == "note"] == [nid]
    assert result["context"]["notes_available"] == result["context"]["tasks_available"] == 1
    assert result["context"]["projects_available"] == 2
    for kind in ("note", "task"):
        [member] = [e for e in rows if e["source_kind"] == kind]
        assert member["metadata_json"]["owner_ids"] == sorted([parent, child])

    sql_calls.clear()
    cmd["question"] = "总结任务"
    _, tasks = review(client, scope=GLOBAL, **cmd)
    assert [e["source_id"] for e in tasks["sources"]] == [tid]
    assert tasks["sources"][0]["metadata_json"]["owner_ids"] == []
    assert not any("project_links" in q for q in sql_calls)

    from settings_commands import batch, preview

    settings = batch(client, preview(client, {"projects_enabled": False}))
    client.headers["X-Feature-Version"] = settings["feature_state"]["version"]
    cmd["question"] = "银河站项目全局状态"
    sql_calls.clear()
    _, hidden = review(client, scope=GLOBAL, **cmd)
    assert hidden["context"]["projects_read"] == 0
    assert {e["source_kind"] for e in hidden["sources"]} == {"note", "task"}
    assert all(not e["metadata_json"].get("owner_ids") for e in hidden["sources"])
    assert not any("project_links" in q for q in sql_calls)


def test_changed_inventory_requires_new_confirmation(client):
    cmd = setup(client)
    cmd["question"] = "分析最近计划"
    body, _ = review(client, scope=GLOBAL, **cmd)
    post(client, "/tasks", title="新记录")
    assert client.post(API + "questions", json=body).status_code == 409
    for invalid in [
        dict(GLOBAL, task_ids=[]),
        dict(GLOBAL, kind="selected_notes"),
        dict(GLOBAL, include_global=1),
    ]:
        assert confirmed_post(client, "/ai/questions", scope=invalid, **cmd).status_code == 422


def test_empty_week_is_not_an_unsupported_guess(client, db):
    body, preview = review(client, scope=GLOBAL, mode="agent", **setup(client))
    assert not preview["payloads"]
    ack = submit(client, body)
    drain(db)
    result = client.get(API + "requests/" + ack["request_id"]).json()["data"]["result_json"]
    assert "没有找到" in result["answer"] and not result["citations"]


def test_rolling_windows_include_today():
    today = date(2026, 12, 28)
    assert window("近一年内的任务总结", today) == ("rolling", date(2025, 12, 29), date(2026, 12, 29))
    assert window("最近十二个月", today) == window("过去1年", today)
    assert window("近半年", today)[1] == date(2026, 6, 29)
    assert window("近两周", today)[1] == date(2026, 12, 15)
    assert window("过去 30 天", today)[1] == date(2026, 11, 29)
    assert window("最近一年", date(2024, 2, 29))[1] == date(2023, 3, 1)
    assert window("近一个月", date(2024, 3, 31))[1] == date(2024, 3, 1)
    assert window("去年", today) == ("year", date(2025, 1, 1), date(2026, 1, 1))


def test_global_question_reads_live_periods_with_their_notes_only(client, db, sql_calls):
    from app.core.types import uid
    from app.modules.captures.schema import period_bindings

    cmd = dict(setup(client), question="银河")
    rows = [post(client, "/notes", title="银河", markdown=str(i)).json()["data"] for i in range(3)]
    with db.engine.begin() as conn:
        conn.execute(period_bindings.insert(), [
            dict(library_id=row["library_id"] if i == 0 else uid(), kind="month",
                 day_key=date(2026, 10 + i, 1), note_id=row["id"], block_id=uid(), revision=1)
            for i, row in enumerate(rows[:2])
        ])
    sql_calls.clear()
    _, view = review(client, scope=GLOBAL, **cmd)
    sources = {s["note_id"]: s["metadata_json"] for s in view["sources"]}
    assert set(sources) == {row["id"] for row in rows}
    first = sources[rows[0]["id"]]
    assert (first["period"], first["period_start"]) == ("month", "2026-10-01")
    assert all("period" not in sources[n["id"]] for n in rows[1:])
    reads = [q for q in sql_calls if "period_bindings" in q]
    assert len(reads) == 1 and "notes.markdown" in reads[0]
    assert sum("FROM notes " in q for q in sql_calls) == 1

    sql_calls.clear()
    _, plain = review(client, scope={"kind": "all"}, **cmd)
    assert all("period" not in s["metadata_json"] for s in plain["sources"])
    assert all("period_bindings" not in q for q in sql_calls)


def test_task_overview_skips_note_bodies_but_still_checks_excluded_members(client, sql_calls):
    cmd = dict(setup(client), question="总结任务")
    first = post(client, "/notes", title="任务", markdown="仅确认成员").json()["data"]
    sql_calls.clear()
    body, view = review(client, scope=GLOBAL, **cmd)
    reads = [sql for sql in sql_calls if "notes.markdown" in sql]
    assert [m["id"] for m in view["excluded"]] == [first["id"]]
    assert view["context"]["notes_available"] == view["context"]["notes_read"] == 0
    post(client, "/notes", title="other", markdown="another")
    assert client.post(API+"questions", json=body).status_code == 409
    assert not reads


def test_global_preview_counts_all_notes_and_only_excerpts_winners(client, monkeypatch):
    from app.modules.ai import global_context

    monkeypatch.setattr(global_context, "NOTE_LIMIT", 2)
    cmd = dict(setup(client), question="todo")
    for i in range(3):
        post(client, "/notes", title=str(i), markdown="todo")
    post(client, "/notes", title="strong", markdown="todo todo todo")
    post(client, "/notes", title="pending", markdown="- [ ] item")
    _, view = review(client, scope=GLOBAL, **cmd)
    assert view["context"]["notes_available"] == 5
    assert view["context"]["notes_read"] == 2
    assert [e["title"] for e in view["sources"]] == ["pending", "strong"]
    assert len(view["excluded"]) == 3


def test_task_overview_includes_actual_activity_and_omits_unrelated_notes(client, db, monkeypatch):
    from app.modules.ai import global_context

    cmd = setup(client)
    monkeypatch.setattr(global_context, "TASK_LIMIT", 2)
    post(client, "/notes", title="任务总结", markdown="无关正文")
    for day in ("2025-12-28", "2025-12-29", "2026-12-28", "2026-12-29"):
        post(client, "/tasks", title=day, due_date=day)
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 27, 16, 1))
    cmd["question"] = "近一年内的任务总结"
    _, view = review(client, scope=GLOBAL, **cmd)
    context = view["context"]
    assert (context["range_start"], context["range_end"]) == ("2025-12-29", "2026-12-28")
    assert context["task_summary"] == dict(total=2, pending=2, completed=0, cancelled=0)
    assert {s["title"] for s in view["sources"]} == {"2025-12-29", "2026-12-28"}
    post(client, "/tasks", title="本周排期", plan_kind="week", plan_start="2026-12-28")
    _, view = review(client, scope=GLOBAL, **cmd)
    assert view["context"]["tasks_read"] == 2
    assert view["context"]["task_summary"]["total"] == 3


def test_summary_uses_library_dates_for_closed_and_unscheduled_tasks():
    from app.modules.ai.global_context import task_in_period

    window = "rolling", date(2026, 1, 1), date(2027, 1, 1)
    row = dict(plan_kind="none", cancelled_at=None, completed_at=None, created_at=datetime(2025, 12, 31, 16))
    assert task_in_period(row, window, "Asia/Taipei", True)
    assert not task_in_period(row, window, "America/New_York", True)
    row.update(due_date=date(2024, 2, 10), completed_at=datetime(2026, 1, 1))
    assert task_in_period(row, window, "Asia/Taipei", True)
    row.update(due_date=date(2026, 1, 2), completed_at=None, cancelled_at=datetime(2026, 12, 31, 16))
    assert not task_in_period(row, window, "Asia/Taipei", True)


def test_task_summary_counts_beyond_cutoff_and_breaks_ties_by_id(client, db):
    from app.core.types import uid
    from app.modules.tasks.schema import tasks

    args = dict(setup(client), question="总结任务")
    ids = sorted(uid() for _ in range(134))
    stamp = datetime(2026, 10, 1, 1)
    lid = client.get("/api/v1/bootstrap").json()["data"]["library_id"]
    with db.engine.begin() as conn:
        conn.execute(tasks.insert(), [
            dict(id=id, library_id=lid, revision=1, title="同名事项", description="相同内容",
                 plan_kind="none", created_at=stamp, updated_at=stamp,
                 completed_at=stamp if i < 30 else None, cancelled_at=stamp if i < 10 else None,
                 promoted_project_id=uid() if i == 132 else None, trashed_at=stamp if i == 133 else None)
            for i, id in reversed(list(enumerate(ids)))
        ])
    for question, selected, completed, cancelled in [
        ("总结任务", ids[:132], 20, 10), ("汇总未完成任务总结", ids[30:132], 0, 0),
    ]:
        args["question"] = question
        _, page = review(client, scope=GLOBAL, **args)
        context = page["context"]
        assert context["task_summary"] == dict(total=len(selected), completed=completed,
                                               cancelled=cancelled, pending=102)
        assert context["tasks_available"] == len(selected) and context["tasks_read"] == 80
        assert [r["source_id"] for r in page["sources"]] == selected[:80]


def test_named_project_matches_across_task_fields_after_whole_string_normalization(client):
    args = dict(setup(client), question="轨道X、数据块、CaféLab 项目进度总结")
    for title in ("轨道X", "数据块", "CaféLab"):
        send(client, "create", title=title)
    expected = set()
    for title, description in [
        ("轨道", "x" + "z" * 512),
        ("数据", "　块"),
        ("cafe", "\u0301lab"),
        ("临时", "ASCII CAFÉLAB"),
    ]:
        item = post(client, "/tasks", title=title, description=description).json()["data"]
        expected.add(item["id"])
    post(client, "/tasks", title="轨道", description=" x")
    post(client, "/tasks", title="未关联", description="旁支")
    _, preview = review(client, scope=GLOBAL, **args)
    assert preview["context"]["tasks_available"] == len(expected)
    assert {e["source_id"] for e in preview["sources"] if e["source_kind"] == "task"} == expected


def test_named_project_ranking_keeps_family_count_and_evidence_order(client, db):
    from app.core.types import uid
    from app.modules.projects.schema import projects

    args = dict(setup(client), question="银河站项目状态")
    lid = client.get("/api/v1/bootstrap").json()["data"]["library_id"]
    ids = sorted(uid() for _ in range(33))
    stages = [dict(title=f"阶段{i}", done=False, date=None) for i in range(21)]
    common = dict(library_id=lid, description="说明", next_step="", status="Doing", revision=1,
                  updated_at=datetime(2026, 12, 12), milestones=stages)
    # Old imports can contain parent cycles. Count each related project only once.
    with db.engine.begin() as conn:
        conn.execute(projects.insert(), [
            dict(common, id=id, title="银河站" if id == ids[-1] else "中继", parent_id=ids[(i + 1) % len(ids)])
            for i, id in reversed(list(enumerate(ids)))
        ])
        conn.execute(projects.insert().values(**common, id=uid(), title="无关"))
    _, preview = review(client, scope=GLOBAL, **args)
    assert preview["context"]["projects_available"] == len(ids)
    assert preview["context"]["projects_read"] == 16
    sources = preview["sources"]
    assert [s["source_id"] for s in sources] == ids[:15] + [ids[-1]]
    assert sources[0]["metadata_json"]["parent_ids"] == [ids[1]]
    assert sources[14]["metadata_json"]["parent_ids"] == []
    assert sources[-1]["metadata_json"]["parent_ids"] == [ids[0]]
    for item in sources:
        assert item["metadata_json"]["milestone_count"] == 21 and item["metadata_json"]["partial"]
        assert "阶段19" in item["excerpt"] and "阶段20" not in item["excerpt"]
