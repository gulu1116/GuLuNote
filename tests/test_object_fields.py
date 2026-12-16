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
