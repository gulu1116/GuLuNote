from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

from app.core.types import uid
from app.modules.reminders import routes, service
from api_client import origin
from settings_commands import batch, preview
from project_commands import send as project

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


def test_replace_many_deliveries_keeps_unchanged_ids_and_claims(client, db, sql_calls):
    from sqlalchemy import select, update
    from app.modules.reminders.schema import reminders

    rules = [dict(anchor="fixed", at=f"2098-05-07T12:{m:02}+08:00") for m in range(12)]
    task = send(client, TASKS, title="Interview", start_at="2098-05-07T12:00+08:00", reminders=rules)
    original = task["reminder_ids"]
    assert len(set(original)) == 12
    with db.engine.begin() as conn:
        conn.execute(update(reminders).where(reminders.c.id.in_(original[:2])).values(devices=["phone"]))
    revised = [
        dict(anchor="start"),
        rules[1],
        *(dict(anchor="fixed", at=f"2098-05-08T12:{m:02}+08:00") for m in range(10)),
    ]
    sql_calls.clear()
    result = send(
        client, TASKS + "/" + task["id"], "PATCH", **origin(task),
        fields=dict(reminder_ids=original, reminders=revised),
    )
    assert set(original).intersection(result["reminder_ids"]) == {original[1]}
    assert result["reminder_ids"][1] == original[1]
    assert result["reminders"] == [dict(item, minutes=0) for item in revised]
    with db.engine.connect() as conn:
        rows = conn.execute(select(reminders.c.id, reminders.c.devices).where(
            reminders.c.entity_id == task["id"]).order_by(reminders.c.due_at)).all()
    assert [r.id for r in rows] == result["reminder_ids"]
    assert [r.devices for r in rows] == [["phone"], ["phone"]] + [[]] * 10
    assert sum(s.startswith("DELETE FROM reminders") for s in sql_calls) == 1
    assert sum(s.startswith("INSERT INTO reminders") for s in sql_calls) == 1


def test_task_receipts_keep_the_locked_order_without_reloading_unchanged_deliveries(client, sql_calls):
    rules = [dict(anchor="fixed", at=f"2099-03-07T11:{m:02}+08:00") for m in (15, 10, 5)]
    task = send(client, TASKS, title="核对", reminders=rules)
    path = TASKS + "/" + task["id"]
    ids, original = task["reminder_ids"], task["reminders"]

    def reads():
        return [q for q in sql_calls if q.startswith("SELECT") and "FROM reminders" in q]

    def verify(result, indexes):
        assert result["reminder_ids"] == [ids[i] for i in indexes]
        assert result["reminders"] == [original[i] for i in indexes]
        sql_calls.clear()
        current = client.get(path).json()["data"]
        assert current["reminder_ids"] == result["reminder_ids"]
        assert current["reminders"] == result["reminders"]
        assert len(reads()) == 1 and "reminders.devices" not in reads()[0]

    verify(task, [0, 1, 2])
    for keep, indexes in ((rules, [0, 1, 2]), (rules[::2], [0, 2])):
        sql_calls.clear()
        changed = send(client, path, "PATCH", **origin(task),
                       fields=dict(reminders=keep, reminder_ids=task["reminder_ids"]))
        assert len(reads()) == 1
        verify(changed, indexes)
        task = changed

    sql_calls.clear()
    closed = send(client, path + "/completion", "PUT", **origin(task), completed=True)
    assert len(reads()) == 1
    verify(closed, [])
    sql_calls.clear()
    reopened = send(client, path + "/completion", "PUT", **origin(closed), completed=False)
    assert len(reads()) == 1
    verify(reopened, [])


def test_snooze_reuses_the_existing_delivery_at_the_same_minute(client, monkeypatch, sql_calls):
    stamp = datetime(2031, 11, 25, 5, 0)
    monkeypatch.setattr(routes, "now", lambda: stamp)
    monkeypatch.setattr(service, "now", lambda: stamp)
    task = send(
        client, TASKS, title="复查",
        reminders=[dict(anchor="fixed", at=f"2031-11-25T14:{m}+08:00") for m in ("00", "10")],
    )
    first, second = task["reminder_ids"]
    stamp = datetime(2031, 11, 25, 6, 0, 30)
    sql_calls.clear()
    send(client, URL + "/" + first, action="snooze")
    assert sum("FROM reminders" in q for q in sql_calls if q.startswith("SELECT")) == 2
    assert sum(q.startswith("DELETE FROM reminders") for q in sql_calls) == 1
    assert not any("tasks.description" in q for q in sql_calls)
    after = client.get(TASKS + "/" + task["id"]).json()["data"]
    assert after["revision"] == task["revision"]
    assert after["reminder_ids"] == [second] and after["reminders"] == task["reminders"][1:]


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


def test_project_reminder_with_padded_key_cannot_clear_unseen_deliveries(client, sql_calls):
    key = project(client, "create", title="回顾", start_date="2099-12-06")["id"]
    path = URL + "/projects/" + key
    row = client.get(path).json()["data"]
    sql_calls.clear()
    send(client, path, "PUT", **origin(row), reminders=[dict(anchor="start", clock="09:00")])
    assert sum("FROM reminders" in q for q in sql_calls if q.startswith("SELECT")) == 1
    assert sum("FROM library_heads" in q for q in sql_calls) == 1
    assert not any("projects.description" in q or "projects.origin" in q for q in sql_calls)
    sql_calls.clear()
    saved = client.get(path).json()["data"]
    assert not any("reminders.devices" in q for q in sql_calls)
    padded = client.get(path + "%20").json()["data"]
    assert saved["reminder_ids"] and not padded["reminder_ids"]
    response = client.put(path + "%20", json=dict(**origin(padded), operation_id=uid(), reminders=[]))
    assert response.status_code == 409 and response.json()["error"]["code"] == "REVISION_CONFLICT"
    assert client.get(path).json()["data"] == saved


def test_project_paused_reminders_do_not_reappear(client):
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

    task = send(client, TASKS, title="Draft", start_at="2041-11-24T14:30+08:00",
                reminders=[dict(anchor="start", minutes=-15)])
    assert task["reminder_ids"]
    project(client, "upgrade", id=task["id"])
    with db.engine.connect() as conn:
        assert not conn.scalar(select(reminders.c.id).where(reminders.c.entity_id == task["id"]))


def test_project_title_preserves_delivery_and_date_change_reschedules(client, db):
    from sqlalchemy import select
    from app.modules.reminders.schema import reminders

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
