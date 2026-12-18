from sqlalchemy import update

from app.core.types import uid
from app.modules.notes.schema import notes
from app.modules.tasks.schema import tasks


def command(row, **fields):
    return dict(operation_id=uid(), library_id=row["library_id"], library_epoch=row["library_epoch"],
                edit_token=row["edit_token"], expected_revision=row["revision"], **fields)


def create(client):
    def new(kind, **fields):
        return client.post("/api/v1/" + kind, json=dict(
            operation_id=uid(), library_epoch=client.epoch, **fields)).json()["data"]

    a, b = [new("notes", title=name, markdown="original")["id"] for name in "AB"]
    task = new("tasks", title="T", description="D", note_ids=[a, b])
    return "/api/v1/notes/" + a, b, "/api/v1/tasks/" + task["id"]


def test_properties(client, db):
    path, b, task = create(client)
    read = lambda url: client.get(url).json()["data"]
    row = read(path)
    url = path + "/metadata"
    assert row["note_type"] is row["remark"] is row["next_step"] is None
    assert "How" in row["property_fields"]["note_type"]["options"]
    for fields in [dict(note_type="Unknown"), dict(remark=False), dict(next_step=0),
                   dict(next_step="字"*513)]:
        assert client.patch(url, json=command(row, **fields)).status_code == 422
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == row["id"]).values(note_type="Imported"))
    assert client.patch(url, json=command(row, remark="old")).status_code == 409
    old = read(path)
    saved = client.patch(url, json=command(old, remark="", next_step="step")).json()["data"]
    assert saved["note_type"] == "Imported" and saved["remark"] == ""
    saved = client.patch(url, json=command(saved, note_type="How", remark=None)).json()["data"]
    assert saved["note_type"] == "How" and saved["remark"] is None and saved["next_step"] == "step"
    for key in ("markdown", "content_hash", "folder_id", "tag_ids", "created_at", "updated_at"):
        assert saved[key] == row[key]
    assert client.patch(url, json=command(saved, note_type=None)).json()["data"]["note_type"] is None
    original = read(task)
    with db.engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == original["id"]).values(remark="existing"))
    assert client.patch(task, json=command(original, fields=dict(remark=None))).status_code == 409
    edited = client.patch(task, json=command(read(task), fields=dict(next_step="go"))).json()["data"]
    assert edited["description"] == "D" and edited["remark"] == "existing"
    assert edited["note_ids"] == sorted([row["id"], b]) and edited["next_step"] == "go"
    assert client.put(task, json=command(edited, title="renamed")).json()["data"]["next_step"] == "go"
    assert client.patch(task, json=command(read(task), fields=dict(next_step=None))).json()["data"]["next_step"] is None


def test_events(client, db):
    from app.infrastructure.schema import events
    from sqlalchemy import delete
    path, b, task = create(client)
    read = lambda url: client.get(url).json()["data"]
    row = read(path)
    url = path + "/metadata"
    req = command(row, note_type="How", next_step="later")
    saved = client.patch(url, json=req).json()["data"]
    assert client.patch(url, json=req).json()["data"] == saved
    assert client.patch(url, json=dict(req, remark=None)).status_code == 409
    assert client.patch(url, json=command(saved, note_type="How")).json()["data"] == saved
    assert saved["revision"] == "2" and saved["markdown"] == "original"
    assert saved["content_hash"] == row["content_hash"] and saved["note_type"] == "How"
    assert read(task)["note_ids"] == sorted([row["id"], b])
    for nid in (row["id"], b):
        assert read("/api/v1/tasks?note_id=" + nid)["items"][0]["id"] == read(task)["id"]
    page = read(path + "/events?limit=1")
    fact = page["items"][0]
    assert page["coverage_start"] and not page["gaps"] and fact["id"] == saved["event_id"]
    assert fact["operation_id"] == req["operation_id"] and fact["timezone"] and fact["occurred_at"]
    assert "original" not in str(page) and "edit_token" not in str(page)
    seek = "/events?limit=1&cursor=" + page["next_cursor"]
    assert client.get(task + seek).status_code == 409
    assert read(path + seek)["items"][0]["action"] == "create"
    latest = client.patch(url, json=command(saved, next_step="changed")).json()["data"]
    assert client.get(path + seek).status_code == 409
    undo = command(latest, event_id=fact["id"], expected_tree_revision=latest["tree_revision"])
    assert client.post(path+"/structure/undo", json=dict(undo, field="next_step")).status_code == 409
    restored = client.post(path+"/structure/undo", json=dict(undo, field="note_type")).json()["data"]
    assert restored["note_type"] is None and restored["next_step"] == "changed"
    facts = read(path + "/events")["items"]
    assert len(facts) == 4 and facts[0]["delta"]["undo_of"]["operation_id"] == req["operation_id"]
    # 模拟在开始采集前就已存在的任务。
    with db.engine.begin() as conn:
        conn.execute(delete(events).where(events.c.entity_id == read(task)["id"]))
    legacy = read(task + "/events")
    assert legacy["gaps"] and not legacy["coverage_start"]
    completion = command(read(task), completed=True)
    result = client.put(task+"/completion", json=completion).json()["data"]
    assert result == client.put(task+"/completion", json=completion).json()["data"]
    history = read(task + "/events")
    assert history["coverage_start"] and history["gaps"] == legacy["gaps"]
    assert [e["id"] for e in history["items"]] == [result["event_id"]]


def test_event_backup(client, db):
    from app.supervisor.backup import backup
    from app.supervisor.inventory import read_package
    from app.supervisor.candidate import quarantine
    from app.modules.transfer.archive import unpack
    from app.infrastructure.uow import internal
    from app.worker.queue import enqueue

    path, _, _ = create(client)
    old = client.get(path).json()["data"]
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
    quarantine(data, uid())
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
    read = lambda url: client.get(url).json()["data"]
    origin = read(path)
    for key in ("remark", "next_step"):
        base = read(task)
        request = command(base, fields={key: "local"})
        remote = command(base, fields={key: "remote"})
        assert client.patch(task, json=remote).status_code == 200
        current = read(task)
        history = read(task + "/events")["items"]
        assert client.patch(task, json=request).status_code == 409
        assert_same_task(current, read(task))
        assert read(task + "/events")["items"] == history
        confirmed = command(current, fields=request["fields"])
        assert confirmed["operation_id"] != request["operation_id"]
        saved = client.patch(task, json=confirmed).json()["data"]
        assert saved[key] == "local"
        for other in {"remark", "next_step", "description", "title", "note_ids", "note_links"} - {key}:
            assert saved[other] == current[other]
        assert len(saved["note_links"]) == 2 and read(path)["markdown"] == origin["markdown"]
        events = read(task + "/events")["items"]
        assert len(events) == len(history) + 1 and events[0]["id"] == saved["event_id"]
        assert events[0]["operation_id"] == confirmed["operation_id"]


def test_task_detail_shape(client):
    task = client.post("/api/v1/tasks", json={
        "operation_id": uid(), "library_epoch": client.epoch, "title": "valid", "description": "",
    }).json()["data"]
    path = "/api/v1/tasks/" + task["id"]
    row = client.get(path).json()["data"]
    assert row["title"] == "valid" and row["description"] == ""
    assert row["next_step"] is row["remark"] is None
    assert row["edit_token"] and row["note_links"] == row["note_ids"] == []
    for fields in ({"title": " "}, {"description": None}):
        assert client.patch(path, json=command(row, fields=fields)).status_code == 422
    assert_same_task(row, client.get(path).json()["data"])
