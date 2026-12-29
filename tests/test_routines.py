from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from app.core.types import uid
from app.modules.routines import focus, routes
from app.modules.notes.schema import notes
from app.modules.tasks import dates
from test_workspace import preview, batch

F = "/api/v1/focus"
H = "/api/v1/habits"


@pytest.fixture
def clock(client, monkeypatch):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    flags = {
        key: True
        for key in ("focus_enabled", "habits_enabled", "period_enabled")
        if not boot["capabilities"][key]
    }
    if flags:
        batch(client, preview(client, flags))

    def set_time(at):
        stamp = datetime.fromisoformat(at) - timedelta(hours=8)
        for module in (routes, focus, dates):
            monkeypatch.setattr(module, "now", lambda: stamp)

    set_time("2026-11-24T12:00")
    return set_time


def post(client, path, expected=200, **fields):
    res = client.post(path, json=dict(operation_id=uid(), library_epoch=client.epoch, **fields))
    assert res.status_code == expected, res.text
    return res.json().get("data")


def get(client, path):
    res = client.get(path)
    assert res.status_code == 200, res.text
    return res.json()["data"]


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


def goal(client):
    return get(client, H)["targets"][0]


def change(client, action, expected=200, **data):
    row = goal(client)
    return post(client, H, expected, action=action, id=row["id"], revision=row["revision"], **data)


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
    change(client, "archive")
    impact = goal(client)["impact"]
    assert impact["count"] == 6 and impact["dates"] == ["2026-11-21"]
    change(client, "purge", preview=impact["preview"])
    assert not get(client, H)["targets"]
    with db.engine.connect() as conn:
        assert "已完成 · Walk" in conn.scalar(select(notes.c.markdown).where(notes.c.id == key))


def test_focus_targets_exclude_finished_tasks(client, clock):
    from test_notes import post
    from test_task_links import origin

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
