"""Retired direct writes still serve matching old acknowledgements without repeating the write."""

import pytest
from sqlalchemy import select
from app.core.types import digest, uid
from app.infrastructure.schema import heads, receipts
from app.modules.notes.schema import notes


@pytest.mark.parametrize("kind", ["move", "title", "tags", "settings"])
def test_retired_commands_replay_only_the_recorded_result(client, db, kind):
    original = client.post("/api/v1/notes", json=dict(
        operation_id=uid(), library_epoch=client.epoch, title="当前标题", markdown="正文",
    )).json()["data"]
    nid = original["id"]
    fields = {
        "move": dict(target_folder_id=original["folder_id"]),
        "title": dict(title="旧标题"),
        "tags": dict(tag_ids=[]),
        "settings": dict(value="Asia/Taipei"),
    }
    intent = dict(library_epoch=client.epoch, operation_id=uid(), expected_revision="1", **fields[kind])
    method = "POST" if kind == "move" else "PUT"
    path = "/settings/timezone" if kind == "settings" else f"/notes/{nid}/{kind}"

    def send(**changes):
        return client.request(method, "/api/v1" + path, json={**intent, **changes})

    def seq():
        with db.engine.connect() as conn:
            return conn.scalar(select(heads.c.write_seq).where(heads.c.library_id == original["library_id"]))

    before = seq()
    fresh = send()
    assert fresh.status_code == 409 and fresh.json()["error"]["code"] == "REVISION_CONFLICT"
    response = {"revision": "2", **fields[kind]}
    with db.engine.begin() as conn:
        conn.execute(receipts.insert(), dict(
            library_id=original["library_id"], epoch=client.epoch, operation_id=intent["operation_id"],
            route=None, local_only=True, http_status=200, response_json=response,
            request_hash=digest({"route": f"{method} {path}", "payload": intent}),
        ))
    same = send()
    assert same.status_code == 200 and same.headers["X-Operation-Replayed"] == "true"
    assert same.json()["data"] == response
    assert send(expected_revision="2").json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    assert seq() == before
    with db.engine.begin() as conn:
        assert conn.scalar(select(notes.c.title).where(notes.c.id == nid)) == "当前标题"
        if kind != "settings":
            conn.execute(notes.update().where(notes.c.id == nid).values(state="trashed"))
    if kind != "settings":
        missing = send()
        assert missing.status_code == 410 and missing.json()["error"]["code"] == "NOTE_DELETED"
        assert "data" not in missing.json()
    assert seq() == before


@pytest.mark.parametrize("resource", ["notes", "tasks", "uploads"])
def test_legacy_creation_rechecks_the_recorded_object_after_matching_the_digest(client, db, resource):
    from app.modules.tasks.schema import tasks

    def command(**fields):
        return dict(library_epoch=client.epoch, operation_id=uid(), **fields)

    def send(payload):
        return client.post("/api/v1/" + resource, json=payload)

    if resource == "uploads":
        owner = client.post("/api/v1/notes", json=command(title="所属笔记")).json()["data"]["id"]
        payload = command(writer_id=None, note_id=owner, capture_id=None, category="attachment", file_name="old.bin",
                          declared_mime="application/octet-stream", expected_bytes=5)
    elif resource == "tasks":
        payload = command(title="之前任务", description="", plan_kind="none", plan_start=None, due_date=None,
                          note_ids=[], reminders=None, reminder_ids=[], start_at=None, end_at=None, status=None,
                          task_type="todo", priority="normal")
    else:
        payload = command(title="旧笔记", markdown="内容", folder_id=None)
    created = send(payload)
    assert created.status_code == 200
    result = created.json()["data"]
    with db.engine.begin() as conn:
        conn.execute(receipts.update().where(receipts.c.operation_id == payload["operation_id"]).values(
            route=None, local_only=True,
        ))
    checked = client.get("/api/v1/operations/" + payload["operation_id"], params={"library_epoch": client.epoch})
    assert checked.json()["data"] == {"state": "unknown"}
    replay = send(payload)
    assert replay.headers["X-Operation-Replayed"] == "true" and replay.json()["data"] == result
    with db.engine.begin() as conn:
        if resource == "tasks":
            conn.execute(tasks.delete().where(tasks.c.id == result["id"]))
        else:
            nid = owner if resource == "uploads" else result["id"]
            conn.execute(notes.update().where(notes.c.id == nid).values(state="trashed"))
    field = "file_name" if resource == "uploads" else "title"
    assert send({**payload, field: "changed"}).json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    unavailable = send(payload)
    assert unavailable.status_code == (404 if resource == "tasks" else 410)
    assert "data" not in unavailable.json()
