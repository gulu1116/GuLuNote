from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from app.core.types import uid
from app.modules.notes.schema import notes
from api_client import get, origin
from time_commands import F, H, change, goal, post


def test_focus_aggregate_picks_the_same_latest_tie_without_private_fields(client, clock, sql_calls):
    from datetime import date
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.global_extras import read_context

    db = client.app.state.db
    target = post(client, "/api/v1/notes", title="不应出现在汇总的标题")["id"]
    ids = []
    for _ in range(2):
        key = post(client, F, action="start", kind="note", target_id=target)["id"]
        ids.append(key)
        post(client, F, action="stop", id=key, revision=1)
        post(client, F, action="correct", id=key, revision=2, remark="私有备注")
    items = get(client, F)["details"]["items"]
    assert {item["id"] for item in items} == set(ids)
    assert all(item["target"]["id"] == target and item["remark"] == "私有备注" for item in items)
    sql_calls.clear()
    with db.engine.begin() as conn:
        _, window, _, (hit,) = read_context(locked_tx(db, conn), "2026-11-24 专注", 8)
    assert window == ("day", date(2026, 11, 24), date(2026, 11, 25))
    period = get(client, "/api/v1/periods/week/2026-11-24")
    assert hit["source_id"] == max(ids) and "提前终止 2 轮" in hit["excerpt"]
    assert any(r[0] == "专注" and r[2] == "0 分钟 · 完成 0 轮" for r in period["items"])
    assert "私有备注" not in str(hit) and "不应出现在汇总的标题" not in str(hit)
    queries = [s for s in sql_calls if "FROM focus_sessions" in s]
    assert len(queries) == 2
    assert all("focus_sessions.remark" not in s and "focus_sessions.target" not in s for s in queries)


def test_pause_and_stop_each_advance_the_running_clock_once(client, clock, monkeypatch):
    from unittest.mock import Mock
    from app.modules.routines import focus

    key = post(client, F, action="start")["id"]
    advance = Mock(wraps=focus.advance)
    monkeypatch.setattr(focus, "advance", advance)
    clock("2026-11-24T12:01")
    post(client, F, action="pause", id=key, revision=1)
    clock("2026-11-24T12:03")
    post(client, F, action="resume", id=key, revision=2)
    clock("2026-11-24T12:07")
    post(client, F, action="stop", id=key, revision=3)
    assert advance.call_count == 3
    row, = get(client, F)["details"]["items"]
    assert row["seconds"] == row["total"] == 300


def test_timer_reads_each_distinct_calendar_range_once(client, clock, sql_calls):
    clock("2026-11-22T23:50")
    key = post(client, F, action="start")["id"]
    clock("2026-11-23T00:15")
    post(client, F, action="finish", id=key)
    clock("2026-11-25T12:00")
    for day, seconds, completed, shared in [
        ("2026-11-22", 600, 0, False),
        ("2026-11-23", 900, 1, True),
        ("2026-11-25", 0, 0, True),
        ("2025-01-01", 0, 0, False),
    ]:
        sql_calls.clear()
        state = get(client, F + "?day=" + day)
        week, details = state["week"], state["details"]
        assert (week["seconds"], week["starts"], week["completed"]) == (900, 1, 1)
        assert (details["seconds"], details["completed"]) == (seconds, completed)
        assert [item["total"] for item in details["items"]] == ([1500] if seconds else [])
        history = [q for q in sql_calls if "FROM focus_sessions" in q and "ORDER BY focus_sessions.started_at" in q]
        if shared:
            query, = history
            assert "CASE WHEN" in query and "focus_sessions.remark" in query
        else:
            # Independent indexed ranges avoid sorting the intervening dates or rereading a tied week.
            weekly, selected = history
            assert "focus_sessions.remark" not in weekly and "focus_sessions.remark" in selected
            assert all(query.count("focus_sessions.started_at <") == 1 for query in history)


def test_focus_same_second_order_matches_the_selected_day_query(client, clock):
    from datetime import datetime, timedelta
    from uuid import UUID
    from app.modules.routines.schema import focus_sessions as sessions

    db = client.app.state.db
    clock("2026-11-29T12:00")
    left = datetime(2026, 11, 23, 16)
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        rows = []
        for i in range(90):
            # Immediate stops may collide within one second, even on different targets.
            when = left + timedelta(hours=i // 3)
            rows.append(dict(
                library_id=lid, id=str(UUID(int=(i * 41) % 97 + 1)), status="stopped", revision=2,
                minutes=25, started_at=when, ended_at=when, segments=[], remark=str(i),
                target=dict(kind="note", id=str(UUID(int=i + 1)), title=str(i)),
            ))
        conn.execute(sessions.insert(), rows)
        expected = conn.execute(select(sessions).where(
            sessions.c.library_id == lid, sessions.c.status != "cancelled",
            sessions.c.started_at < left + timedelta(days=1),
            sessions.c.ended_at.is_(None) | (sessions.c.ended_at >= left),
        ).order_by(sessions.c.started_at.desc())).mappings().all()
    details = get(client, F + "?day=2026-11-24")["details"]
    assert [item["id"] for item in details["items"]] == [row["id"] for row in expected]
    assert [item["title"] for item in details["targets"]] == [row["remark"] for row in expected]


def test_serial_focus_and_midnight(client, clock):
    clock("2026-11-23T23:50")

    def start(_):
        return client.post(
            F, json=dict(operation_id=uid(), library_epoch=client.epoch, action="start")
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(start, range(2))) == [200, 409]
    active = get(client, F)["active"]
    clock("2026-11-24T00:15")
    assert get(client, F + "?day=2026-11-23")["details"]["seconds"] == 600
    assert get(client, F)["details"]["seconds"] == 900
    for _ in range(2):
        post(client, F, action="finish", id=active["id"])
    week = get(client, F)["week"]
    assert week["completed"] == 1 and week["seconds"] == 1500 and week["days"][1]["completed"] == 1
    post(client, F, 409, action="cancel", id=active["id"], revision=1)


def test_focus_cancel_stop_and_overlap(client, clock):
    post(client, F, action="start")
    clock("2026-11-24T12:26")
    key = post(client, F, action="start")["id"]
    clock("2026-11-24T12:38")
    post(client, F, action="pause", id=key, revision=1)
    clock("2026-11-24T12:41")
    assert get(client, F)["active"]["elapsed"] == 720
    post(client, F, action="stop", id=key, revision=2)
    last = post(client, F, action="start")["id"]
    clock("2026-11-24T12:45")
    post(client, F, action="cancel", id=last, revision=1)
    info = get(client, F)["details"]
    assert (info["starts"], info["completed"], info["stopped"], info["seconds"]) == (
        2,
        1,
        1,
        37 * 60,
    )
    post(client, F, 409, action="correct", id=key, revision=3, start="2026-11-24T12:24+08:00")
    post(
        client,
        F,
        action="correct",
        id=key,
        revision=3,
        start="2026-11-24T12:27+08:00",
        remark="调整",
    )
    assert get(client, F)["details"]["seconds"] == 36 * 60


def test_long_habit_history_keeps_streaks_without_visiting_every_empty_year(client, clock, monkeypatch):
    from app.modules.routines import habits

    key = post(client, H, action="create", title="Read", start_day="1900-01-01")["id"]
    for revision, day in enumerate(["2026-11-23", "1900-01-01", "2026-11-22"], 1):
        post(client, H, action="check", id=key, revision=revision, day=day, remark=day, done=True)
    original = habits.planned
    visits = 0

    def count(row, day):
        nonlocal visits
        visits += 1
        return original(row, day)

    monkeypatch.setattr(habits, "planned", count)
    row = get(client, H + "?week=1900-01-01&month=2026-11-01")["targets"][0]
    assert (row["current"], row["longest"], row["last_day"]) == (2, 2, "2026-11-23")
    assert row["cells"]["1900-01-01"] == "1900-01-01"
    assert row["cells"]["2026-11-23"] == "2026-11-23"
    assert row["cells"]["2026-11-24"] is None
    assert visits < 100


def test_streak_skips_whole_pauses_and_counts_the_first_resumed_day():
    from datetime import date
    from app.modules.routines.habits import planned_days, streaks

    class Breaks(list):
        visits = 0

        def __iter__(self):
            self.visits += 1
            return super().__iter__()

    first = date(1900, 1, 1)
    today = date(2026, 11, 23)
    pauses = Breaks([["1900-01-02", "2000-01-01"], ["1999-01-01", str(today)]])
    row = dict(start_day=first, end_day=None, breaks=pauses,
               rules=[{"from": str(first), "weekdays": list(range(7))}])
    checked = {first, today, date(1950, 1, 1)}
    assert list(planned_days(row, first, today)) == [first, today]
    assert streaks(row, checked, today, today) == dict(current=2, longest=2, last_day=str(today))
    pauses[-1][1] = None
    assert streaks(row, checked, today, today) == dict(current=1, longest=1, last_day=str(first))
    assert pauses.visits < 30
    # Legacy boundaries compare as stored, without parsing them as alternate ISO forms.
    row["breaks"] = [["1900-01-02", "2025-12-31T12:00"]]
    assert list(planned_days(row, first, date(2026, 1, 1))) == [first, date(2026, 1, 1)]


def test_habit_plan_advances_once_across_overlapping_pauses_and_rule_changes():
    from datetime import date
    from app.modules.routines.habits import planned_days, streaks

    class Rules(list):
        scans = 0

        def __reversed__(self):
            self.scans += 1
            return super().__reversed__()

    def day(n):
        return date(2024, 1, n)

    rules = Rules([
        {"from": str(day(1)), "weekdays": list(range(7))},
        {"from": str(day(5)), "weekdays": [4]},
        {"from": str(day(3)), "weekdays": [0, 2, 4, 6]},
    ])
    pauses = [[str(day(6)), str(day(8))], [str(day(5)), "2024-01-07T12:00"]]
    row = dict(start_day=day(1), end_day=None, rules=rules, breaks=pauses)
    assert list(planned_days(row, day(1), day(12))) == list(map(day, [1, 2, 3, 8, 10, 12]))
    # Ignore a future check and inactive days. Today's incomplete check is still open.
    hits = set(map(day, [1, 2, 3, 4, 5, 8, 12]))
    assert streaks(row, hits, day(10), day(10)) == dict(current=4, longest=4, last_day=str(day(8)))
    assert streaks(row, hits, day(11), day(11)) == dict(current=0, longest=4, last_day=str(day(8)))
    assert streaks(row, hits, day(12), day(12)) == dict(current=1, longest=4, last_day=str(day(12)))
    assert rules.scans == 4
    assert row["breaks"][0][0] == str(day(6))


def test_habit_aggregates_skip_remarks_and_respect_the_report_cutoff(client, clock, sql_calls):
    key = post(client, H, action="create", title="Study", start_day="2026-10-31")["id"]
    for revision, day in enumerate(["2026-10-31", "2026-11-01", "2026-11-02"], 1):
        post(client, H, action="check", id=key, revision=revision, day=day, remark="历史备注", done=True)
    sql_calls.clear()
    stats = get(client, "/api/v1/reports/time?start=2026-11-01&end=2026-11-01")["time"]["habits"]
    item = stats["targets"][0]
    assert (item["current"], item["longest"], item["last_day"]) == (2, 2, "2026-11-01")
    assert (stats["due"], stats["done"], stats["full_days"]) == (1, 1, 1)
    month = get(client, "/api/v1/periods/month/2026-11-01")
    assert any(row[0] == "打卡" and row[2] == "2/24 · 全勤 2 天" for row in month["items"])
    reads = [q for q in sql_calls if "FROM habit_checks" in q]
    assert len(reads) == 2 and all("habit_checks.remark" not in q for q in reads)
    assert "habit_checks.day BETWEEN" in reads[-1]
    schedules = [q for q in sql_calls if "FROM habits " in q]
    assert len(schedules) == 2 and all("habits.remark" not in q for q in schedules)
    assert "habits.title" in schedules[0] and "habits.title" not in schedules[1]
    assert "habits.start_day <=" in schedules[1] and "habits.end_day >=" in schedules[1]


def test_habit_report_and_period_cutoff_follow_the_stored_zone(client, db, clock, monkeypatch, sql_calls):
    from app.infrastructure.schema import settings
    from app.modules.reflection import activity
    from app.modules.tasks import dates

    monkeypatch.setattr(activity, "now", lambda: dates.now())
    post(client, H, action="create", title="晨读", start_day="2026-11-22")
    # A restored library can still have its old settings override.
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        assert lib["timezone"] == "Asia/Shanghai"
        conn.execute(settings.insert().values(
            library_id=lib["id"], key="timezone", value_json="UTC", revision=1
        ))
    for at, due in [("07:59:59", 2), ("08:00:00", 3)]:
        clock("2026-11-24T" + at)
        sql_calls.clear()
        report = get(client, "/api/v1/reports/time?start=2026-11-22&end=2026-11-24")
        assert report["timezone"] == "Asia/Shanghai"
        assert report["time"]["habits"]["due"] == due
        month = get(client, "/api/v1/periods/month/2026-11-01")
        assert any(row[0] == "打卡" and row[2].startswith(f"0/{due} ·") for row in month["items"])
        assert sum("FROM app_settings" in q for q in sql_calls) == 2


def test_habit_mutations_scope_reads_and_keep_exact_ids(client, clock, sql_calls):
    def run(action, status=200, **fields):
        sql_calls.clear()
        item = post(client, H, status, action=action, **fields)
        return item, [q for q in sql_calls if "FROM habits " in q]

    first, _ = run("create", title="First")
    second, created = run("create", title="Second")
    _, changed = run("check", id=second["id"], revision=1, day="2026-11-24", done=True)
    for missing in [first["id"] + " ", "无效🌱", "", None]:
        run("pause", 404, id=missing, revision=1)
    run("up", 422, id=first["id"], revision=1)
    run("down", 422, id=second["id"], revision=2)
    run("up", id=second["id"], revision=2)
    rows = get(client, H)["targets"]
    assert [(r["id"], r["revision"]) for r in rows] == [(second["id"], 3), (first["id"], 2)]
    _, settings = run("settings", diary="ask")
    assert len(created) == 1 and "habits.position" in created[0] and "habits.rules" not in created[0]
    assert len(changed) == 1 and "habits.id =" in changed[0]
    assert not settings


def test_habit_neighbors_use_the_same_tie_order_and_reject_stale_boundaries(client, clock, sql_calls):
    from sqlalchemy import update
    from app.modules.routines.schema import habits

    keys = sorted(post(client, H, action="create", title=str(i))["id"] for i in range(5))
    db = client.app.state.db
    with db.engine.begin() as conn:
        conn.execute(update(habits).where(habits.c.id.in_(keys)).values(position=7))
        sample = conn.execute(select(habits).where(habits.c.id == keys[0])).mappings().one()
        other = uid()
        conn.execute(habits.insert().values(**dict(sample, id=other, library_id=uid())))
    for action, edge in [("up", keys[0]), ("down", keys[-1])]:
        for bad in (edge + " ", "无效", None, other):
            post(client, H, 404, action=action, id=bad, revision=1)
        post(client, H, 409, action=action, id=edge, revision=2)
        post(client, H, 422, action=action, id=edge, revision=1)
    post(client, H, action="up", id=keys[2], revision=1)
    sql_calls.clear()
    post(client, H, action="down", id=keys[2], revision=2)
    reads = [q for q in sql_calls if "FROM habits " in q]
    data = get(client, H)["targets"]
    assert [t["id"] for t in data] == keys
    assert [t["revision"] for t in data] == [1, 2, 3, 2, 1]
    assert len(reads) == 1 and "LIMIT" in reads[0] and "habits.rules" not in reads[0]


def test_weekdays_rules_and_undo(client, clock):
    clock("2026-11-26T12:00")
    post(client, H, action="create", title="Reading", weekdays=[0, 2, 4], start_day="2026-11-23")
    change(client, "check", day="2026-11-23", done=True)
    for action, done in [(False, 1), (True, 2), (False, 1), (True, 2)]:
        change(client, "check", day="2026-11-25", done=action)
        data = get(client, H)
        assert data["week"]["due"] == 2 and data["week"]["done"] == done
    change(client, "check", 422, day="2026-11-27", done=True)
    change(client, "edit", title="Reading", weekdays=[1, 3])
    clock("2026-11-27T14:00")
    assert goal(client)["due"] == 2
    change(client, "pause")
    clock("2026-12-02T14:00")
    change(client, "resume")
    assert goal(client)["current"] == 2


@pytest.mark.parametrize("weekly", [False, True], ids=["habit", "period"])
def test_managed_sections_cannot_overwrite_fenced_text_with_mixed_newlines(client, clock, weekly):
    from note_commands import edit

    day = "2026-11-24"
    post(client, H, action="create", title="Walk", start_day=day)
    post(client, H, action="settings", diary="ask")
    url = "/api/v1/periods/week/" + day if weekly else H + "/diary"
    boot = get(client, "/api/v1/bootstrap")
    scope = {k: boot[k] for k in ("library_id", "authorization_version")}
    if weekly:
        nid = post(client, url, action="open", **scope)["note_id"]
    else:
        nid = post(client, url, day=day, create=True)["id"]
    path = "/api/v1/notes/" + nid
    note = get(client, path)
    body = note["markdown"]
    block = body[body.index("## 周期汇总" if weekly else "## 今日打卡"):]
    # The unrelated heading occupies line 1 after Markdown normalizes lone CRs.
    body = "开头\r# 手写\r\u0060\u0060\u0060\n" + block + "\n\u0060\u0060\u0060\n"
    edit(client, note, body)
    saved = get(client, path)
    assert saved["markdown"] == body
    change(client, "check", day=day, done=True)
    if weekly:
        view = get(client, url)
        args = dict(scope, action="refresh", edit_token=view["edit_token"], expected_revision=view["revision"])
    else:
        args = dict(day=day)
    result = client.post(url, json=dict(operation_id=uid(), library_epoch=client.epoch, **args))
    current = get(client, path)
    assert current["markdown"] == body and current["revision"] == saved["revision"]
    assert result.status_code == 409 and result.json()["error"]["code"] == "CHECK_SOURCE"
    if weekly:
        assert view["state"] == "edited"
    edit(client, current, "开头\r手写\r\n" + block)
    if weekly:
        view = get(client, url)
        assert view["state"] == "intact"
        post(client, url, action="refresh", edit_token=view["edit_token"], expected_revision=view["revision"], **scope)
    else:
        post(client, url, day=day)
    changed = get(client, path)["markdown"]
    assert changed.startswith("开头\r手写\r\n## ") and changed != "开头\r手写\r\n" + block


def test_habit_diary_keeps_purged_lines_but_removes_unscheduled_ones(client, clock, db, sql_calls):
    day = "2026-11-24"
    post(client, H, action="settings", diary="ask")
    paused, removed, done = [
        post(client, H, action="create", title=title)["id"] for title in ("暂缓", "已清除", "继续")
    ]
    note = post(client, H + "/diary", day=day, create=True)["id"]
    post(client, H, action="pause", id=paused, revision=1)
    post(client, H, action="archive", id=removed, revision=1)
    row = next(t for t in get(client, H)["targets"] if t["id"] == removed)
    post(client, H, action="purge", id=removed, revision=row["revision"], preview=row["impact"]["preview"])
    post(client, H, action="check", id=done, revision=1, day=day, done=True)
    sql_calls.clear()
    assert post(client, H + "/diary", day=day)["id"] == note
    with db.engine.connect() as conn:
        body = conn.scalar(select(notes.c.markdown).where(notes.c.id == note))
    assert "暂缓" not in body and body.index("已完成 · 继续") < body.index("待完成 · 已清除")
    reads = [q for q in sql_calls if "FROM habits " in q or "FROM habit_checks " in q]
    assert len(reads) == 1 and "habit_checks.day =" in reads[0] and "habits.remark" not in reads[0]


def test_streak_repair_and_diary_consent(client, clock, db, sql_calls):
    post(client, H, action="create", title="Walk", start_day="2026-11-19")
    for day in [19, 20, 22, 23, 24]:
        assert change(client, "check", day=f"2026-11-{day}", done=True)["diary"] == "off"
    post(client, H, action="settings", diary="ask")
    assert goal(client)["current"] == 3
    assert change(client, "check", day="2026-11-21", done=True)["diary"] == "ask"
    assert goal(client)["current"] == 6
    assert get(client, H)["week"]["done"] == 2
    post(client, H + "/diary", 409, day="2026-11-21")
    with db.engine.connect() as conn:
        assert not conn.scalar(select(notes.c.id))
    change(client, "check", day="2026-11-21", done=False)
    assert goal(client)["current"] == 3
    key = post(client, H + "/diary", day="2026-11-21", create=True)["id"]
    assert change(client, "check", day="2026-11-21", done=True)["diary"] == "write"
    sql_calls.clear()
    post(client, H + "/diary", day="2026-11-21")
    assert sum("FROM period_bindings" in q for q in sql_calls) == 1
    assert sum("FROM notes " in q and "notes.state" in q for q in sql_calls) == 1
    assert any("FROM habit_checks" in q and "habit_checks.day =" in q for q in sql_calls)
    change(client, "archive")
    row = goal(client)
    impact = row["impact"]
    assert impact["count"] == 6 and impact["dates"] == ["2026-11-21"]
    post(client, H, 409, action="purge", id=row["id"], revision=row["revision"], preview="stale")
    assert goal(client) == row
    sql_calls.clear()
    post(client, H, action="purge", id=row["id"], revision=row["revision"], preview=impact["preview"])
    assert any("FROM habit_checks" in q and "habit_checks.habit_id =" in q for q in sql_calls)
    assert not get(client, H)["targets"]
    with db.engine.connect() as conn:
        assert "已完成 · Walk" in conn.scalar(select(notes.c.markdown).where(notes.c.id == key))


def test_focus_targets_exclude_finished_tasks(client, clock):
    from api_client import post

    task = post(client, "/tasks", title="温习课程").json()["data"]
    note = post(client, "/notes", title="温习材料").json()["data"]
    url = F + "/targets"
    before = client.get(url, params={"q": "温习"}).json()["data"]
    assert {row["id"] for row in before} == {task["id"], note["id"]}
    assert client.put(
        "/api/v1/tasks/" + task["id"] + "/completion",
        json={**origin(task), "operation_id": uid(), "completed": True},
    ).is_success
    assert client.get(url, params={"target_id": task["id"]}).json()["data"] == []
    after = client.get(url, params={"q": "温习"}).json()["data"]
    assert [row["id"] for row in after] == [note["id"]]


def test_focus_choices_preserve_ties_literal_search_and_same_id_across_kinds(client, db, clock, sql_calls):
    from app.modules.projects.schema import projects
    from app.modules.tasks.schema import tasks
    from project_commands import send
    from settings_commands import batch, preview

    groups = {
        "task": (tasks, post(client, "/api/v1/tasks", title="task")),
        "note": (notes, post(client, "/api/v1/notes", title="note")),
        "project": (projects, send(client, "create", title="project")),
    }
    keys = sorted(uid() for _ in range(62))
    with db.engine.begin() as conn:
        for kind, (table, seed) in groups.items():
            item = conn.execute(select(table).where(table.c.id == seed["id"])).mappings().one()
            conn.execute(table.insert(), [
                dict(item, id=k, title=kind + ("蓝%/_" if i % 2 else "蓝A/B"))
                for i, k in enumerate(keys)
            ])

    def target_queries():
        return [q for q in sql_calls if any(f"FROM {t.name} " in q for t, _ in groups.values())]

    def choices(**params):
        sql_calls.clear()
        res = client.get(F + "/targets", params=params)
        assert res.status_code == 200
        assert len(target_queries()) == 1
        return [(v["kind"], v["id"]) for v in res.json()["data"]]

    assert choices(q="蓝") == [(g, k) for g in groups for k in keys[:60]]
    assert choices(q="%/_") == [(g, k) for g in groups for k in keys[1::2]]
    assert choices(q="%/_", target_id=keys[0]) == []
    assert choices(target_id=keys[-1]) == [(g, keys[-1]) for g in groups]
    for kind, (table, _) in groups.items():
        sql_calls.clear()
        goal_id = post(client, F, action="start", kind=kind, target_id=keys[-1])["id"]
        queries = target_queries()
        assert len(queries) == 1 and f"FROM {table.name} " in queries[0] and "UNION" not in queries[0]
        assert get(client, F)["active"]["target"] == dict(kind=kind, id=keys[-1], title=kind + "蓝%/_")
        post(client, F, action="cancel", id=goal_id, revision=1)

    batch(client, preview(client, {"projects_enabled": False}))
    assert choices(target_id=keys[1]) == [("task", keys[1]), ("note", keys[1])]
    post(client, F, 404, action="start", kind="project", target_id=keys[1])


def test_calendar_dates_are_checked_before_disabled_tool_access(client, clock, sql_calls):
    from settings_commands import batch, preview

    batch(client, preview(client, {"focus_enabled": False, "habits_enabled": False}))
    for path in (F + "?day=1000-12-31", H + "?week=9999-01-01", H + "?month=1000-12-01"):
        sql_calls.clear()
        response = client.get(path)
        assert response.status_code == 422 and not sql_calls
        assert response.json()["error"]["code"] == "INVALID_DATE"
    for path in (F + "/targets", F + "?day=1001-01-01", H + "?month=9998-12-01"):
        response = client.get(path)
        assert response.status_code == 403
        error = response.json()["error"]
        assert error["code"] == "FEATURE_DISABLED"
        assert error["message"] == "请先在功能设置中开启该工具。"
