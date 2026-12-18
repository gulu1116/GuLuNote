from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest
from sqlalchemy import select, func

from app.core.types import uid
from app.infrastructure.schema import events
from app.modules.tasks import dates
from test_task_links import origin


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
