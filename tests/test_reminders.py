from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

from app.core.types import uid
from app.modules.reminders import routes, service
from test_task_links import origin
from test_workspace import preview, batch

URL = "/api/v1/reminders"
TASKS = "/api/v1/tasks"


def send(client, path, method="POST", **fields):
    response = client.request(
        method, path, json=dict(library_epoch=client.epoch, operation_id=uid()) | fields
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_reschedule_deduplicate_and_snooze(client, monkeypatch):
    def at(day, minute):
        stamp = datetime(2031, 11, day, 6, minute)
        monkeypatch.setattr(routes, "now", lambda: stamp)
        monkeypatch.setattr(service, "now", lambda: stamp)

    def pending():
        return client.get(URL).json()["data"]["items"]

    at(24, 0)
    task = send(
        client,
        TASKS,
        title="Interview",
        start_at="2031-11-24T14:30+08:00",
        reminders=[dict(anchor="start", minutes=-15)],
    )
    path = TASKS + "/" + task["id"]
    task = send(
        client,
        path,
        "PATCH",
        **origin(task),
        fields=dict(
            start_at="2031-11-25T14:30+08:00",
            reminder_ids=task["reminder_ids"],
            reminders=[
                dict(anchor="start", minutes=-25),
                dict(anchor="fixed", at="2031-11-25T14:05+08:00"),
            ],
        ),
    )
    assert len(task["reminder_ids"]) == 1 and len(task["reminders"]) == 2
    at(24, 15)
    assert not pending()
    at(25, 5)
    (item,) = pending()
    assert not item["missed"] and task["status"] == "Doing"

    def claim(device):
        return send(client, URL + "/" + item["id"], action="claim", device=device)["claimed"]

    with ThreadPoolExecutor(3) as pool:
        assert sorted(pool.map(claim, ["desktop", "desktop", "phone"])) == [False, True, True]
    at(25, 8)
    assert pending()[0]["missed"] and not claim("other")
    for _ in range(2):
        send(client, URL + "/" + item["id"], action="snooze")
    assert not pending()
    at(25, 18)
    (delayed,) = pending()
    for _ in range(2):
        send(client, URL + "/" + delayed["id"], action="ignore")
    assert not pending()
    current = client.get(path).json()["data"]
    assert current["status"] == "Doing" and current["revision"] == task["revision"]


def test_invalid_and_disabled_rules_do_not_replay(client):
    response = client.post(
        TASKS,
        json=dict(
            library_epoch=client.epoch,
            operation_id=uid(),
            title="Past",
            reminders=[dict(anchor="fixed", at="2020-01-01T10:00+08:00")],
        ),
    )
    assert response.status_code == 422
    assert not client.get(TASKS).json()["data"]["items"]
    task = send(
        client,
        TASKS,
        title="Deadline",
        end_at="2099-01-02",
        reminders=[dict(anchor="end", clock="09:00")],
    )
    path = TASKS + "/" + task["id"]
    batch(client, preview(client, dict(reminders_enabled=False)))
    batch(client, preview(client, dict(reminders_enabled=True)))
    current = client.get(path).json()["data"]
    assert current["end_at"] == "2099-01-02" and not current["reminders"]
    task = send(
        client,
        path,
        "PATCH",
        **origin(current),
        fields=dict(reminders=[dict(anchor="end", clock="09:00")]),
    )
    closed = send(client, path + "/completion", "PUT", **origin(task), completed=True)
    assert not closed["reminders"]
    assert not send(client, path + "/completion", "PUT", **origin(closed), completed=False)[
        "reminders"
    ]


def test_project_paused_reminders_do_not_reappear(client):
    from test_projects import send as project

    key = project(client, "create", title="Review", start_date="2099-12-06")["id"]
    path = URL + "/projects/" + key
    row = client.get(path).json()["data"]
    send(client, path, "PUT", **origin(row), reminders=[dict(anchor="start", clock="09:00")])
    assert client.get(path).json()["data"]["reminders"]
    project(client, "status", id=key, status="Paused")
    assert client.get(path).status_code == 404
    project(client, "status", id=key, status="Doing")
    assert not client.get(path).json()["data"]["reminders"]


def test_promoted_task_stops_reminding(client, db):
    from sqlalchemy import select
    from app.modules.reminders.schema import reminders
    from test_projects import send as project

    task = send(client, TASKS, title="Draft", start_at="2041-11-24T14:30+08:00",
                reminders=[dict(anchor="start", minutes=-15)])
    assert task["reminder_ids"]
    project(client, "upgrade", id=task["id"])
    with db.engine.connect() as conn:
        assert not conn.scalar(select(reminders.c.id).where(reminders.c.entity_id == task["id"]))


def test_project_title_preserves_delivery_and_date_change_reschedules(client, db):
    from sqlalchemy import select
    from app.modules.reminders.schema import reminders
    from test_projects import send as project

    key = project(client, "create", title="Review", start_date="2099-12-06")["id"]
    path = URL + "/projects/" + key

    def delivery():
        with db.engine.connect() as conn:
            return conn.execute(select(reminders).where(
                reminders.c.entity_type == "project", reminders.c.entity_id == key
            )).mappings().one()

    row = client.get(path).json()["data"]
    send(client, path, "PUT", **origin(row), reminders=[dict(anchor="start", clock="09:00")])
    first = delivery()
    project(client, "edit", id=key, title="New title", start_date="2099-12-06")
    assert delivery() == first
    project(client, "edit", id=key, title="New title", start_date="2099-12-07")
    next_day = delivery()
    assert next_day["id"] != first["id"] and next_day["rules"] == first["rules"]
    assert (next_day["due_at"] - first["due_at"]).total_seconds() == 86400
