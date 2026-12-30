from sqlalchemy import update

from app.core.types import uid
from app.modules.notes.schema import notes
from app.modules.tasks.schema import tasks
from api_client import command, get
from note_commands import linked_task as create


def test_properties(client, db):
    path, b, task = create(client)
    row = get(client, path)
    url = path + "/metadata"
    assert row["note_type"] is row["remark"] is row["next_step"] is None
    assert "How" in row["property_fields"]["note_type"]["options"]
    for fields in [dict(note_type="Unknown"), dict(remark=False), dict(next_step=0),
                   dict(next_step="字"*513)]:
        assert client.patch(url, json=command(row, **fields)).status_code == 422
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == row["id"]).values(note_type="Imported"))
    assert client.patch(url, json=command(row, remark="old")).status_code == 409
    old = get(client, path)
    saved = client.patch(url, json=command(old, remark="", next_step="step")).json()["data"]
    assert saved["note_type"] == "Imported" and saved["remark"] == ""
    saved = client.patch(url, json=command(saved, note_type="How", remark=None)).json()["data"]
    assert saved["note_type"] == "How" and saved["remark"] is None and saved["next_step"] == "step"
    for key in ("markdown", "content_hash", "folder_id", "tag_ids", "created_at", "updated_at"):
        assert saved[key] == row[key]
    assert client.patch(url, json=command(saved, note_type=None)).json()["data"]["note_type"] is None
    original = get(client, task)
    with db.engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == original["id"]).values(remark="existing"))
    assert client.patch(task, json=command(original, fields=dict(remark=None))).status_code == 409
    edited = client.patch(task, json=command(get(client, task), fields=dict(next_step="go"))).json()["data"]
    assert edited["description"] == "D" and edited["remark"] == "existing"
    assert edited["note_ids"] == sorted([row["id"], b]) and edited["next_step"] == "go"
    assert client.put(task, json=command(edited, title="renamed")).json()["data"]["next_step"] == "go"
    assert client.patch(task, json=command(get(client, task), fields=dict(next_step=None))).json()["data"]["next_step"] is None


def test_events(client, db):
    from app.infrastructure.schema import events
    from sqlalchemy import delete
    path, b, task = create(client)
    row = get(client, path)
    url = path + "/metadata"
    req = command(row, note_type="How", next_step="later")
    saved = client.patch(url, json=req).json()["data"]
    assert client.patch(url, json=req).json()["data"] == saved
    assert client.patch(url, json=dict(req, remark=None)).status_code == 409
    assert client.patch(url, json=command(saved, note_type="How")).json()["data"] == saved
    assert saved["revision"] == "2" and saved["markdown"] == "original"
    assert saved["content_hash"] == row["content_hash"] and saved["note_type"] == "How"
    assert get(client, task)["note_ids"] == sorted([row["id"], b])
    for nid in (row["id"], b):
        assert get(client, "/api/v1/tasks?note_id=" + nid)["items"][0]["id"] == get(client, task)["id"]
    page = get(client, path + "/events?limit=1")
    fact = page["items"][0]
    assert page["coverage_start"] and not page["gaps"] and fact["id"] == saved["event_id"]
    assert fact["operation_id"] == req["operation_id"] and fact["timezone"] and fact["occurred_at"]
    assert "original" not in str(page) and "edit_token" not in str(page)
    seek = "/events?limit=1&cursor=" + page["next_cursor"]
    assert client.get(task + seek).status_code == 409
    assert get(client, path + seek)["items"][0]["action"] == "create"
    latest = client.patch(url, json=command(saved, next_step="changed")).json()["data"]
    assert client.get(path + seek).status_code == 409
    undo = command(latest, event_id=fact["id"], expected_tree_revision=latest["tree_revision"])
    assert client.post(path+"/structure/undo", json=dict(undo, field="next_step")).status_code == 409
    restored = client.post(path+"/structure/undo", json=dict(undo, field="note_type")).json()["data"]
    assert restored["note_type"] is None and restored["next_step"] == "changed"
    facts = get(client, path + "/events")["items"]
    assert len(facts) == 4 and facts[0]["delta"]["undo_of"]["operation_id"] == req["operation_id"]
    # 模拟在开始采集前就已存在的任务。
    with db.engine.begin() as conn:
        conn.execute(delete(events).where(events.c.entity_id == get(client, task)["id"]))
    legacy = get(client, task + "/events")
    assert legacy["gaps"] and not legacy["coverage_start"]
    completion = command(get(client, task), completed=True)
    result = client.put(task+"/completion", json=completion).json()["data"]
    assert result == client.put(task+"/completion", json=completion).json()["data"]
    history = get(client, task + "/events")
    assert history["coverage_start"] and history["gaps"] == legacy["gaps"]
    assert [e["id"] for e in history["items"]] == [result["event_id"]]


def test_event_coverage_uses_revision_order_across_pages_and_mapped_epochs(client, db, sql_calls):
    from datetime import datetime, timedelta
    from sqlalchemy import delete, select
    from app.core.types import iso
    from app.infrastructure.schema import events, history_epochs

    path, _, task = create(client)
    start = datetime(2026, 10, 1)
    prior = uid()
    # 事件时间与修订反序。相同修订按事件 id 排，空修订仍展示，未知世代不可见。
    facts = [
        (None, None, client.epoch), (None, 2, prior), (3, 4, client.epoch),
        (4, 4, prior), (4, 5, client.epoch), (8, 9, prior), (9, 10, uid()),
    ]
    with db.engine.begin() as conn:
        template = dict(conn.execute(select(events).where(
            events.c.entity_id == path.rsplit("/", 1)[1])).mappings().one())
        conn.execute(history_epochs.insert().values(library_id=template["library_id"], epoch=prior))
        conn.execute(delete(events).where(events.c.id == template["id"]))
        conn.execute(events.insert(), [
            dict(template, id=str(i).zfill(36), epoch=epoch, item=i, before_revision=before,
                 after_revision=after, effective_at=start - timedelta(hours=i))
            for i, (before, after, epoch) in enumerate(facts)
        ])
        conn.execute(update(notes).where(notes.c.id == template["entity_id"]).values(revision=12))

    def read(suffix):
        sql_calls.clear()
        data = get(client, path + "/events" + suffix)
        assert data["coverage_start"] == iso(start - timedelta(hours=1))
        assert data["gaps"] == [
            dict(after_revision="2", through_revision="3"), dict(after_revision="5", through_revision="8"),
            dict(after_revision="9", through_revision="12"),
        ]
        return data

    full = read("")
    full_calls = list(sql_calls)
    assert [int(event["id"]) for event in full["items"]] == list(range(6))
    batch, pages = read("?limit=2"), []
    while True:
        pages.extend(batch["items"])
        if not batch["has_more"]:
            break
        batch = read("?limit=2&cursor=" + batch["next_cursor"])
    assert pages == full["items"]
    sql_calls.clear()
    assert get(client, task + "/events")["gaps"] == []
    assert not any("tasks.description" in q or "notes.markdown" in q or "notes.remark" in q
                   for q in [*sql_calls, *full_calls])
    for calls in (full_calls, sql_calls):
        assert sum("FROM business_events" in q for q in calls) == 1


def test_event_backup(client, db):
    from app.supervisor.backup import backup
    from app.supervisor.inventory import read_package
    from app.supervisor.candidate import quarantine
    from app.modules.transfer.archive import unpack
    from app.infrastructure.uow import internal
    from app.worker.jobs import enqueue

    path, _, _ = create(client)
    old = get(client, path)
    saved = client.patch(path+"/metadata", json=command(old, remark="one")).json()["data"]
    token = uid()
    internal(db, client.epoch, lambda tx: enqueue(
        tx, "test", {"data": [{"preview_token": token}], "feature_version": token}, uid()))
    archive = db.config.root / "backups" / "properties.zip"
    backup(db, archive)
    files = unpack(archive)
    for value in (token, old["edit_token"], saved["edit_token"]):
        assert value.encode() not in files["database.json"]
        assert value.encode().hex().encode() not in files["database.sql"]
    _, data, _ = read_package(archive)
    data = quarantine(data, uid())
    assert not data["operation_receipts"] and not data["changes"]
    assert all(job["state"] == "needs_confirmation" for job in data["jobs"])
    fact, = [e for e in data["business_events"] if e["id"] == saved["event_id"]]
    assert fact["epoch"] == client.epoch and fact["delta"]["remark"] == [None, "one"]
    assert data["library_history_epochs"] == [dict(library_id=old["library_id"], epoch=client.epoch)]


def assert_same_task(original, latest):
    # The response includes the observation time, even when no write occurred.
    assert latest["as_of"] >= original["as_of"]
    assert latest == {**original, "as_of": latest["as_of"]}


def test_task_property_conflict(client, db):
    path, b, task = create(client)
    origin = get(client, path)
    for key in ("remark", "next_step"):
        base = get(client, task)
        request = command(base, fields={key: "local"})
        remote = command(base, fields={key: "remote"})
        assert client.patch(task, json=remote).status_code == 200
        current = get(client, task)
        history = get(client, task + "/events")["items"]
        assert client.patch(task, json=request).status_code == 409
        assert_same_task(current, get(client, task))
        assert get(client, task + "/events")["items"] == history
        confirmed = command(current, fields=request["fields"])
        assert confirmed["operation_id"] != request["operation_id"]
        saved = client.patch(task, json=confirmed).json()["data"]
        assert saved[key] == "local"
        for other in {"remark", "next_step", "description", "title", "note_ids", "note_links"} - {key}:
            assert saved[other] == current[other]
        assert len(saved["note_links"]) == 2 and get(client, path)["markdown"] == origin["markdown"]
        events = get(client, task + "/events")["items"]
        assert len(events) == len(history) + 1 and events[0]["id"] == saved["event_id"]
        assert events[0]["operation_id"] == confirmed["operation_id"]


def test_task_detail_shape(client):
    task = client.post("/api/v1/tasks", json={
        "operation_id": uid(), "library_epoch": client.epoch, "title": "valid", "description": "",
    }).json()["data"]
    path = "/api/v1/tasks/" + task["id"]
    row = get(client, path)
    assert row["title"] == "valid" and row["description"] == ""
    assert row["next_step"] is row["remark"] is None
    assert row["edit_token"] and row["note_links"] == row["note_ids"] == []
    for fields in ({"title": " "}, {"description": None}):
        assert client.patch(path, json=command(row, fields=fields)).status_code == 422
    assert_same_task(row, get(client, path))
