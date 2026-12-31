from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest
from sqlalchemy import select, func

from app.core.types import uid
from app.infrastructure.schema import events
from app.modules.tasks import dates
from api_client import origin


@pytest.fixture
def actions(client, monkeypatch):
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 16, 2))

    def send(path="", task=None, method="POST", status_code=200, **payload):
        base = origin(task) if task else {"library_epoch": client.epoch}
        url = "/api/v1/tasks" + ("/" + task["id"] if task else "") + path
        response = client.request(method, url, json={"operation_id": uid(), **base, **payload})
        assert response.status_code == status_code, response.text
        return response.json()["data" if status_code == 200 else "error"]

    return send


def test_task_creation_reads_the_zone_only_for_set_endpoints_and_keeps_nulls(actions, db, sql_calls):
    sql_calls.clear()
    task = actions(title="无时刻", start_at=None, end_at=None, due_date=None)
    assert not any("FROM app_settings" in s for s in sql_calls)
    assert task["start_at"] is None and task["end_at"] is None
    with db.engine.connect() as c:
        delta = c.scalar(select(events.c.delta).where(events.c.entity_id == task["id"]))
    assert {"start_date", "start_timezone", "start_utc", "due_date", "end_timezone", "end_utc"} <= set(delta["fields"])

    sql_calls.clear()
    precise = actions(title="有时间", start_at="2026-12-16T11:00+08:00", end_at="2026-12-16T12:00+08:00")
    assert sum("FROM app_settings" in s for s in sql_calls) == 1
    assert precise["start_at"] == "2026-12-16T11:00+08:00"
    invalid = actions(title="缺时间", task_type="schedule", start_at=None, status_code=422)
    assert invalid["message"] == "Schedule needs time"
    assert actions(title="错时差", end_at="2026-12-16T12:00+09:00", status_code=422)["code"] == "INVALID_INPUT"


def test_lifecycle_replay_concurrent_and_trash(actions, client, db):
    ids = [
        client.post(
            "/api/v1/notes", json=dict(title=t, operation_id=uid(), library_epoch=client.epoch)
        ).json()["data"]["id"]
        for t in "AB"
    ]
    t = actions(
        title="  Test  ", note_ids=ids, start_at="2026-12-16", end_at="2026-12-17T00:00+08:00"
    )
    assert (t["status"], t["priority"], t["title"]) == ("Doing", "normal", "Test")
    actions("", t, "PUT", 409, due_date=None)
    t = actions("", t, "PUT", description="changed")
    assert t["end_at"] == "2026-12-17T00:00+08:00" and t["note_ids"] == sorted(ids)
    actions("", t, "PATCH", 422, fields={"status": "Done"})

    def finish(op):
        return client.put(
            "/api/v1/tasks/" + t["id"] + "/completion",
            json={**origin(t), "operation_id": op, "completed": True},
        )

    operations = [uid(), uid()]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(finish, operations))
    assert sorted(r.status_code for r in results) == [200, 409]
    i = next(i for i, r in enumerate(results) if r.status_code == 200)
    done = results[i].json()["data"]
    assert finish(operations[i]).json()["data"] == done
    assert actions("/completion", done, "PUT", completed=True) == done
    with db.engine.connect() as c:
        assert (
            c.scalar(select(func.count()).select_from(events).where(events.c.action == "complete"))
            == 1
        )
    trash = actions("/delete", done)
    assert not client.get("/api/v1/tasks").json()["data"]["items"]
    assert client.get("/api/v1/trash?kind=task").json()["data"]["items"][0]["id"] == t["id"]
    row = client.post(
        "/api/v1/trash/task/" + t["id"] + "/restore", json={**origin(trash), "operation_id": uid()}
    ).json()["data"]
    for k in ("completed_at", "id", "note_ids", "end_at", "start_at", "status"):
        assert row[k] == done[k]
    opened = actions("/completion", row, "PUT", completed=False)
    assert opened["status"] == "Doing"
    cancelled = actions("/cancel", opened, reason="later")
    assert cancelled["cancelled_at"] and cancelled["cancel_reason"] == "later"
    reopened = actions("/reopen", cancelled)
    assert reopened["status"] == "Todo"
    assert actions("", reopened, "PATCH", fields={"status": None})["status"] == "Doing"


def test_edit_preserves_both_scheduling_guards_when_type_or_zone_differs(actions, db):
    from app.infrastructure.schema import settings

    task = actions(title="待办")
    missing = actions("", task, "PATCH", 422, fields={"task_type": "schedule"})
    assert missing["message"] == "Schedule needs time"
    scheduled = actions(title="日程", task_type="schedule", start_at="2026-12-14")
    clearing = actions("", scheduled, "PATCH", 422, fields={"task_type": "todo", "start_at": None})
    assert clearing["message"] == "Schedule needs time"

    # Old backups can have a settings override different from the library calendar.
    with db.engine.begin() as conn:
        library = db.identity(conn)
        assert library["timezone"] == "Asia/Shanghai"
        conn.execute(settings.insert().values(
            library_id=library["id"], key="timezone", value_json="UTC", revision=1
        ))
    change = dict(start_at="2026-12-15T20:00Z", end_at="2026-12-15")
    preview = actions("/schedule-preview", task, fields=change)
    assert preview["after"]["start_at"] == "2026-12-15T20:00+00:00"
    for method, data in (("PATCH", {"fields": change}), ("PUT", change)):
        conflict = actions("", task, method, 422, **data)
        assert conflict["message"] == "End precedes start"


def test_simple_edits_and_preview_reuse_the_validated_time_range(actions):
    from unittest.mock import patch

    task = actions(title="待办", start_at="2026-12-17")
    with patch.object(dates, "bounds", wraps=dates.bounds) as bounds:
        task = actions("", task, "PUT", title="新标题")
        assert bounds.call_count == 1
        task = actions("", task, "PATCH", fields={"priority": "high"})
        assert bounds.call_count == 2
        forecast = actions("/schedule-preview", task, fields={"end_at": "2026-12-20"})
        assert bounds.call_count == 3
    assert forecast["required"] is False and forecast["conflict"] is False


def test_dates_views_and_preview(actions, client):
    items = [
        actions(title="A", plan_kind="day", plan_start="2026-12-15", due_date="2026-12-17"),
        actions(title="E", due_date="2026-12-15"),
        actions(title="today", plan_kind="day", plan_start="2026-12-16"),
        actions(title="goal", plan_kind="week", plan_start="2026-12-14"),
        actions(title="conflict", plan_kind="day", plan_start="2026-12-17", due_date="2026-12-16"),
        actions(title="none"),
    ]

    def ids(path):
        return {t["id"] for t in client.get("/api/v1/" + path).json()["data"]["items"]}

    assert ids("dashboard/summary") == {items[i]["id"] for i in (1, 2, 4)}
    assert ids("tasks?view=day&anchor_date=2026-12-16") == {items[i]["id"] for i in (2, 4)}
    assert ids("tasks?view=none") == {items[5]["id"]}
    t = items[0]
    fields = {"start_at": "2026-12-15"}
    actions("", t, "PATCH", 409, fields=fields)
    preview = actions("/schedule-preview", t, fields=fields, archive_day_a=True)
    auth = dict(archive_day_a=True, preview_token=preview["preview_token"])
    actions("", t, "PATCH", 409, fields={"start_at": "2026-12-16"}, **auth)
    updated = actions("", t, "PATCH", fields=fields, **auth)
    assert updated["plan_start"] is None and updated["id"] in ids("dashboard/summary")
    cleared = actions("", updated, "PATCH", fields={"start_at": None})
    assert cleared["plan_kind"] == "none"
    restore = dict(restore_day_a_event_id=updated["event_id"])
    preview = actions("/schedule-preview", cleared, **restore)
    restored = actions("", cleared, "PATCH", preview_token=preview["preview_token"], **restore)
    assert restored["plan_start"] == t["plan_start"]
    actions(title="invalid", status_code=422, task_type="schedule")
    actions(title="invalid", status_code=422, start_at="2026-12-17", end_at="2026-12-16")
    actions(
        title="invalid", status_code=422, due_date="2026-12-16", end_at="2026-12-16T00:00+08:00"
    )
    actions(
        title="span", task_type="schedule", start_at="2026-12-18", end_at="2026-12-19T00:00+08:00"
    )
    assert len(ids("tasks?view=day&anchor_date=2026-12-18")) == 1
    assert not ids("tasks?view=day&anchor_date=2026-12-19")


def test_calendar_after_zone_change_across_a_skipped_day(actions, client, monkeypatch):
    actions(title="跳日零点", start_at="2011-12-30")
    actions(title="当天截止", end_at="2011-12-31")
    actions(title="前日截止", end_at="2011-12-30")
    actions(title="边界前", end_at="2011-12-30T17:59+08:00")
    actions(title="边界点", end_at="2011-12-30T18:00+08:00")
    actions(title="跨日", start_at="2011-11-01", end_at="2012-02-01")
    actions(title="跨年", plan_kind="day", plan_start="2011-12-31", end_at="2012-02-12")
    actions(title="已过期", plan_kind="month", plan_start="2011-11-01")
    actions(title="远期", start_at="2014-01-25")
    # The skipped midnight and the next midnight denote the same instant in Apia.
    def listing(zone, day):
        clock = dates.Clock(zone, datetime(2011, 12, 31))
        monkeypatch.setattr(dates.Clock, "read", lambda *_: clock)
        response = client.get("/api/v1/tasks", params=dict(view="day", anchor_date=day))
        assert response.status_code == 200
        return {t["title"] for t in response.json()["data"]["items"]}

    assert listing("Pacific/Apia", "2011-12-31") == {"跳日零点", "当天截止", "边界点", "跨日", "跨年"}
    days = client.get("/api/v1/actions/plan?view=month").json()["data"]["days"]
    for day, placed in (("2011-12-30", False), ("2011-12-31", True)):
        assert any(item["title"] == "跳日零点" for item in days[day]["items"]) is placed
    schedule = client.get("/api/v1/actions/plan?view=schedule").json()["data"]
    assert schedule["visible"] == 0 and schedule["reschedule"] == 1
    assert not listing("UTC", "0001-01-01")
    assert not listing("UTC", "9999-12-30")


def test_dateless_tasks_stay_in_review_and_skip_calendar_scans(actions, client, monkeypatch):
    monkeypatch.setattr("app.modules.tasks.service.now", dates.now)
    pending = actions(title="待安排", status="Todo")
    finished = actions(title="已完成", status="Doing")
    actions("/completion", finished, "PUT", completed=True)
    actions(title="过期目标", plan_kind="week", plan_start="2026-11-30")
    current = actions(title="本周事项", end_at="2026-12-16")

    def read(path, **params):
        response = client.get("/api/v1/" + path, params=params)
        assert response.status_code == 200
        return response.json()["data"]

    result = read("actions/today", states="Todo,Done", group="unplanned")
    assert (result["incomplete_tasks"], result["unplanned"]) == (3, 1)
    group = result["groups"]["unplanned"]
    assert (group["total"], group["done"]) == (2, 1)
    assert [t["id"] for t in group["items"]] == [finished["id"], pending["id"]]
    assert read("tasks", view="none")["total"] == 2

    seen = set()
    bounds = dates.bounds

    def inspect(task, zone):
        seen.add(task["id"])
        return bounds(task, zone)

    monkeypatch.setattr(dates, "bounds", inspect)
    for path in ("actions/today", "dashboard/summary"):
        for states, count in (("Todo,Done", 1), ("Doing", 0), ("", 0)):
            result = read(path, states=states)
            assert (result["incomplete_tasks"], result["unplanned"]) == (3, count)
    assert read("actions/today", q="  ", states="Todo")["unplanned"] == 1
    week = read("actions/plan", view="week", include_done=True)
    assert (week["visible"], week["reschedule"]) == (1, 1)
    assert read("tasks", view="week")["total"] == 1
    assert current["id"] in seen
    assert not seen.intersection({pending["id"], finished["id"]})
    filtered = read("actions/today", q="安排")
    assert (filtered["incomplete_tasks"], filtered["unplanned"]) == (1, 1)


def test_today_groups_and_paging(actions, client, monkeypatch):
    for count, fields in [
        (11, dict(end_at="2026-12-16T10:00+08:00")),
        (12, dict(end_at="2026-12-16", start_at="2026-12-16")),
        (13, dict(start_at="2026-12-16")),
    ]:
        for i in range(count):
            actions(title=str(i), status="Todo" if i == 0 else "Doing", **fields)

    def get(**params):
        return client.get("/api/v1/actions/today", params=params)

    first = get().json()["data"]
    assert first["total"] == 36 and first["overdue"] == 11
    assert [len(g["items"]) for g in first["groups"].values()] == [10, 10, 10]
    cursor = first["groups"]["starting"]["next_cursor"]
    assert get(group="ending", cursor=cursor).status_code == 409
    more = get(group="starting", cursor=cursor).json()["data"]
    assert list(more["groups"]) == ["starting"] and len(more["groups"]["starting"]["items"]) == 3
    assert get(states="Todo,Done,Todo").json()["data"]["total"] == 3
    assert get(states="").json()["data"]["total"] == 0
    assert len(client.get("/api/v1/dashboard/summary").json()["data"]["items"]) == 5
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 16, 2, 1))
    assert get(group="starting", cursor=cursor).status_code == 409


def test_gap_and_fold():
    from app.core.errors import Problem

    zone = "America/New_York"
    with pytest.raises(Problem):
        dates.parse("2026-03-08T02:15-05:00", zone)
    assert dates.parse("2026-11-01T01:30-05:00", zone) != dates.parse(
        "2026-11-01T01:30-04:00", zone
    )


def test_plan_positions_and_move_undo(client, actions):
    url = "/api/v1/actions/plan"

    def plan(view="future", date="2026-12-16", **params):
        response = client.get(url, params=dict(view=view, anchor_date=date, **params))
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def at(p, day):
        return {item["id"]: item for item in p["days"][day]["items"]}

    wed, fri = "2026-12-16", "2026-12-18"
    old = actions(title="move", plan_kind="day", plan_start=wed, due_date=fri)
    original = plan("week")
    assert at(original, wed)[old["id"]]["placement"] == "arrangement" and not at(original, fri)
    moved = actions("", old, "PATCH", fields={"plan_start": "2026-12-23"})
    assert moved["end_at"] == fri
    w = at(plan("week"), fri)[old["id"]]
    assert w["placement"] == "deadline" and w["conflict"]
    assert at(plan("week", "2026-12-23"), "2026-12-23")[old["id"]]["conflict"]
    restored = actions("/undo", moved, event_id=moved["event_id"])
    assert restored["plan_start"] == wed and restored["end_at"] == fri
    assert client.get(url, params=dict(view="future", anchor_date="2026-11-30")).status_code == 422
    actions(title="expired", plan_kind="day", plan_start=fri, due_date="2026-12-15")
    long = actions(
        title="across", task_type="schedule", start_at="2026-12-30", end_at="2027-01-02T00:00+08:00"
    )
    current = actions(title="already", start_at="2026-12-13", end_at=fri)
    now = plan()
    assert now["total"] == 3 and at(now, fri)[current["id"]]["ongoing"]
    assert long["id"] in at(now, "2026-12-30")
    assert plan(date="2027-01-01")["total"] == 0
    assert plan("schedule", "2027-01-01")["total"] == 1
    assert not at(plan("schedule", "2027-01-01"), "2027-01-02")


def test_calendar_selection_and_cursor(client, actions):
    api = "/api/v1/actions/plan"
    day = "2026-12-25"

    def get(view="future", **p):
        r = client.get(api, params=dict(view=view, **p))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    start = day + "T14:30+08:00"
    a = actions(title="same", start_at=start)
    b = actions(title="same", task_type="schedule", start_at=start)
    c = actions(title="same", task_type="schedule", end_at=day)
    assert get()["total"] == 3 and get()["conflicts"] == 2
    assert {t["id"] for t in get("schedule")["days"][day]["items"]} == {b["id"], c["id"]}
    assert all(t["id"] != a["id"] for t in get("schedule")["days"][day]["items"])
    for _ in range(8):
        actions(title="more", start_at=day)
    snapshot = get()
    first = snapshot["days"][day]
    assert first["total"] == 11 and len(first["items"]) == 10
    cursor = first["next_cursor"]
    following = get(day=day, cursor=cursor)["days"][day]["items"]
    assert len({t["id"] for t in first["items"] + following}) == 11
    assert (
        client.get(api, params=dict(view="future", day="2026-12-24", cursor=cursor)).status_code
        == 409
    )
    actions(title="more", start_at=day)
    assert client.get(api, params=dict(view="future", day=day, cursor=cursor)).status_code == 409
    assert get(q="same")["total"] == 3


def test_grouped_pages_keep_totals_order_and_off_page_conflicts(client, actions, monkeypatch):
    monkeypatch.setattr("app.modules.tasks.service.now", dates.now)
    day = "2026-12-16"
    for i in range(23):
        task = actions(title=str(i), start_at=day, status="Doing" if i % 3 else "Todo")
        if i % 7 == 0:
            actions("/completion", task, "PUT", completed=True)
    for i in range(12):
        actions(title=f"goal {i}", plan_kind="month", plan_start="2026-12-01")
    for i in range(2):
        actions(title=f"timed {i}", start_at=day+"T15:30+08:00")

    def pages(path, key, group, name, **params):
        def read(**extra):
            response = client.get("/api/v1/actions/" + path, params={**params, **extra})
            assert response.status_code == 200
            return response.json()["data"]

        whole = read(limit=50)
        reference = whole[key][name]
        actual = read(limit=10)
        items = []
        while True:
            page = actual[key][name]
            assert page["total"] == reference["total"] and page["done"] == reference["done"]
            assert {k: v for k, v in actual.items() if k != key} == {
                k: v for k, v in whole.items() if k != key
            }
            items.extend(page["items"])
            if not page["next_cursor"]:
                break
            assert len(page["items"]) == 10 and len(items) < reference["total"]
            actual = read(limit=10, cursor=page["next_cursor"], **{group: name})
            assert list(actual[key]) == [name]
        assert items == reference["items"]
        return whole

    plan = pages("plan", "days", "day", day, view="month", include_done=True)
    assert (plan["total"], plan["visible"], plan["done"], plan["conflicts"]) == (25, 37, 4, 2)
    assert pages("plan", "days", "day", "goals", view="month", include_done=True) == plan
    states = "Doing,Todo,Done"
    today = pages("today", "groups", "group", "starting", states=states)
    assert today["groups"]["starting"]["total"] == 25
    assert today["groups"]["starting"]["done"] == 4
    summary = client.get("/api/v1/dashboard/summary", params={"states": states}).json()["data"]
    assert summary["items"] == today["groups"]["starting"]["items"][:5]


def test_checked_items_stay_in_today_and_summary(client, actions, monkeypatch):
    monkeypatch.setattr("app.modules.tasks.service.now", dates.now)
    first = actions(title="第一项", plan_kind="day", plan_start="2026-12-16")
    actions(title="第二项", plan_kind="day", plan_start="2026-12-16", status="Todo")
    done = actions("/completion", first, "PUT", completed=True)
    late = actions(title="补交", end_at="2026-12-13")
    actions("/completion", late, "PUT", completed=True)

    def get(target="actions/today", states="Doing,Todo,Done", **kw):
        return client.get("/api/v1/" + target, params=dict(states=states, **kw)).json()["data"]

    active = get()
    assert active["total"] == 1 and active["overdue"] == 0 and active["done"] == 2
    start = active["groups"]["starting"]
    assert start["total"] == 2 and start["done"] == 1
    assert start["items"][0]["id"] == done["id"]
    assert start["items"][0]["status"] == "Done"
    assert get(states="Doing,Todo")["done"] == 0
    assert get(q="第一")["total"] == 0 and get(q="第一")["done"] == 1
    assert done["id"] in [row["id"] for row in get("dashboard/summary")["items"]]
    actions("/completion", done, "PUT", completed=False)
    assert get()["total"] == 2
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 17, 2))
    assert get()["done"] == 0


def test_calendar_reuses_boundaries_and_places_midnight_end_only_in_previous_day(client, actions, monkeypatch):
    count = 12
    for i in range(count):
        actions(title=str(i), task_type="schedule", start_at="2026-12-01", end_at="2026-12-31")
    point = actions(title="point", task_type="schedule", start_at="2026-12-05T00:00+08:00",
                    end_at="2026-12-05T00:00+08:00")
    span = actions(title="span", task_type="schedule", start_at="2026-12-03T01:00+08:00",
                   end_at="2026-12-05T00:00+08:00")
    calls = 0
    midnight = dates.midnight

    def convert(day, zone):
        nonlocal calls
        calls += 1
        return midnight(day, zone)

    monkeypatch.setattr(dates, "midnight", convert)
    response = client.get("/api/v1/actions/plan?view=month&limit=15")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["visible"] == data["total"] == count + 2
    assert data["days"]["2026-12-31"]["total"] == count
    assert [k for k, d in data["days"].items() if span["id"] in {t["id"] for t in d["items"]}] == [
        "2026-12-03", "2026-12-04"
    ]
    assert [k for k, d in data["days"].items() if point["id"] in {t["id"] for t in d["items"]}] == [
        "2026-12-05"
    ]
    # Two boundaries per cell and per task, again for the visible signed rows.
    assert calls <= 2 * (31 + 1) + 4 * count


def test_month_year_include_goals_and_count_spans_once(client, actions):
    actions(title="本年目标", plan_kind="year", plan_start="2026-01-01")
    actions(title="本月目标", plan_kind="month", plan_start="2026-12-01")
    actions(title="跨月日程", task_type="schedule", start_at="2026-11-29", end_at="2026-12-03")
    single = actions(title="当天安排", plan_kind="day", plan_start="2026-12-04")
    actions("/completion", single, "PUT", completed=True)

    def get(view, **kw):
        r = client.get("/api/v1/actions/plan", params=dict(view=view, include_done=True, **kw))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    year = get("year")
    assert len(year["days"]) == 13
    assert year["visible"] == 4 and year["done"] == 1
    assert year["days"]["goals"]["total"] == 1
    assert year["days"]["2026-11-01"]["total"] == 1
    assert year["days"]["2026-12-01"]["total"] == 3
    month = get("month")
    assert month["days"]["goals"]["total"] == 1
    assert month["visible"] == 3 and month["done"] == 1
    assert month["days"]["2026-12-02"]["total"] == 1
    assert month["days"]["2026-12-04"]["done"] == 1
    assert get("week", anchor_date="2026-12-04")["visible"] == 2
    assert get("week", anchor_date="2026-12-04")["days"]["2026-12-04"]["done"] == 1
    assert get("month", q="当天")["visible"] == 1


def test_calendar_serializes_one_signed_task_across_all_days(client, actions, db):
    from app.modules.tasks import planning

    span = actions(
        title="跨月日程", task_type="schedule",
        start_at="2026-12-01T10:00+08:00", end_at="2026-12-31T18:00+08:00",
    )
    actions(title="仅月底重叠", task_type="schedule", start_at="2026-12-31T11:00+08:00")
    actions(title="本月目标", plan_kind="month", plan_start="2026-12-01")
    with db.snapshot() as conn:
        data = planning.plan(db, conn, "month", None, 50, None, None, "")
    assert data == client.get("/api/v1/actions/plan?view=month&limit=50").json()["data"]
    days = data["days"]
    assert list(days)[-1] == "goals" and days["goals"]["items"][0]["placement"] == "goal"
    first = days["2026-12-01"]["items"][0]
    assert first["id"] == span["id"] and first["placement"] == "interval" and first["time_conflict"]
    assert all(days[f"2026-12-{d:02d}"]["items"][0] is first for d in range(1, 32))
    page = client.get("/api/v1/actions/plan?view=month&limit=50&day=2026-12-01").json()["data"]
    assert page == dict(data, days={"2026-12-01": days["2026-12-01"]})


def test_calendar_wire_bytes_match_api_envelope_with_links_and_reminders(client, actions, db, monkeypatch):
    from fastapi.responses import JSONResponse
    from app.modules.tasks import planning

    monkeypatch.setattr("app.modules.reminders.service.now", dates.now)
    note = client.post(
        "/api/v1/notes", json=dict(title="材料", operation_id=uid(), library_epoch=client.epoch)
    ).json()["data"]
    description = '第一行 👩‍💻\n\\"\t\u0001\u001a / e\u0301\u2028\u2029'
    actions(
        title="月底", description=description, note_ids=[note["id"]],
        start_at="2026-12-23T14:30+08:00", reminders=[dict(anchor="start", minutes=-15)],
    )
    result = client.get("/api/v1/actions/plan?view=month")
    with db.snapshot() as conn:
        data = planning.plan(db, conn, "month", None, 10, None, None, "")
    row = data["days"]["2026-12-23"]["items"][0]
    assert row["description"] == description
    assert row["note_ids"] == [note["id"]] and row["reminders"][0]["minutes"] == -15
    assert all(type(k) is str for k in row)
    expected = JSONResponse({"data": data, "meta": result.json()["meta"]})
    assert result.content == expected.body
    assert result.headers["content-type"] == expected.headers["content-type"]
    assert result.headers["content-length"] == expected.headers["content-length"]
    assert result.headers["cache-control"] == "no-store"
    assert result.headers["x-operation-replayed"] == "false"
