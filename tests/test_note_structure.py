import pytest
from app.core.types import uid


from sqlalchemy import select
from app.infrastructure.schema import events


def test_structure(client, db, sql_calls):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    client.headers["x-csrf-token"] = boot["csrf_token"]
    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    origin = dict(library_epoch=boot["library_epoch"], library_id=boot["library_id"])
    row = client.post("/api/v1/notes", json=dict(origin, operation_id=uid(), title="start",
                      markdown="content", folder_id=root)).json()["data"]
    path = "/api/v1/notes/"+row["id"]

    def command(item, **fields):
        return dict(origin, operation_id=uid(), edit_token=item["edit_token"],
                    expected_revision=item["revision"], **fields)

    def history():
        sql_calls.clear()
        items = client.get(path+"/structure").json()["data"]["items"]
        assert not any("notes.markdown" in sql for sql in sql_calls)
        assert all(set(item) == {
            "event_id", "field", "before", "after", "available", "source", "time", "batch_id", "operation_id",
        } for item in items)
        return items

    def undo(change):
        return command(row, event_id=change["event_id"], field=change["field"],
                       expected_tree_revision=row["tree_revision"])

    row = client.patch(path+"/metadata",json=command(row,title="A",new_tag_names=["test"])).json()["data"]
    assert row == client.get(path).json()["data"]
    first = {item["field"]:item for item in history()}
    assert set(first) == {"title", "tag_ids"}
    stale = undo(first["tag_ids"])
    for name in ["B","A"]:
        row = client.patch(path+"/metadata",json=command(row,title=name)).json()["data"]
    assert row == client.get(path).json()["data"]
    assert client.patch(path + "/metadata", json=command(row, title="A")).json()["data"] == row
    url = path+"/structure/undo"
    assert client.post(url,json=stale).status_code == 409
    assert client.post(url,json=undo(first["title"])).status_code == 409
    patch = undo(first["tag_ids"])
    assert client.post(url,json=dict(patch,event_id=uid())).status_code == 409
    result = client.post(url,json=patch).json()["data"]
    assert client.post(url,json=patch).json()["data"] == result
    with db.engine.connect() as conn:
        event = conn.execute(select(events).where(events.c.operation_id == patch["operation_id"])).mappings().one()
        assert event["action"] == "metadata"
        assert event["delta"]["undo_of"]["operation_id"] == first["tag_ids"]["operation_id"]
    assert result["tags"] == [] and result["title"] == "A" and result["markdown"] == "content"
    for flag,field in [("favorite","is_favorite"),("pin","is_pinned"),("archive","archived_at")]:
        row = client.get(path).json()["data"]
        sql_calls.clear()
        assert client.put(path+"/"+flag,json=command(row,value=True)).status_code == 200
        assert not any("notes.markdown" in sql for sql in sql_calls)
        row = client.get(path).json()["data"]
        assert row[field]
        result = client.post(url,json=undo(history()[0])).json()["data"]
        assert not result[field] and result["title"] == "A"
    row = client.get(path).json()["data"]
    destination = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "inbox")
    original_manual = row["manual_folder"]
    row = client.patch(path+"/metadata", json=command(row,target_folder_id=destination,
                       expected_tree_revision=row["tree_revision"])).json()["data"]
    move = undo(history()[0])
    assert client.post(url,json=dict(move,expected_tree_revision="99999")).status_code == 409
    result = client.post(url,json=move).json()["data"]
    assert result["folder_id"] == root and result["manual_folder"] == original_manual


def test_structure_respects_history_limit_revision_gaps_and_legacy_saves(client, db):
    from app.infrastructure.uow import locked_tx
    from app.modules.notes.schema import notes
    from test_notes import post

    row = post(client, "/notes", title="现在", markdown="正文").json()["data"]
    nid = row["id"]
    path = f"/api/v1/notes/{nid}/structure"
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        ids = [
            tx.event("note", nid, "metadata", i, i + 1, item=i,
                     delta={"title": ["之前", "现在"] if i % 2 else ["现在", "之前"]})
            for i in range(1, 102)
        ]
        conn.execute(notes.update().where(notes.c.id == nid).values(revision=102))

    def history():
        return client.get(path).json()["data"]["items"]

    items = history()
    assert [item["event_id"] for item in items] == ids[:0:-1]
    assert [item["available"] for item in items] == [True] + [False] * 99
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        last = tx.event("note", nid, "save", 102, 103, delta={"body_changed": True})
        conn.execute(notes.update().where(notes.c.id == nid).values(revision=103))

    assert not history()[0]["available"]
    for action, available in (("save", True), ("restore", False)):
        with db.engine.begin() as conn:
            conn.execute(events.update().where(events.c.id == last).values(
                action=action, delta={"title_changed": False}))
        result = history()
        assert result[0]["event_id"] == ids[-1] and result[0]["available"] is available

    with db.engine.begin() as conn:
        conn.execute(notes.update().where(notes.c.id == nid).values(revision=104))
    assert history() == []


@pytest.mark.parametrize("rename", [False, True])
def test_undo_batch_tag_preserves_later_edits_and_task_links(client, db, rename):
    from app.core.types import content_hash
    from test_notes import post
    from test_object_fields import command, create
    from test_trash_restore_auth import snapshot

    def read(path):
        return client.get(path).json()["data"]

    path, other, task = create(client)
    first = read(path)
    nid = first["id"]
    other_path = "/api/v1/notes/" + other
    selected = {nid: first["revision"], other: read(other_path)["revision"]}
    library = first["library_id"]
    batch = post(
        client, "/notes/batch-preview", action="add", selected=selected,
        target="batch", library_id=library,
    ).json()["data"]
    assert set(batch["ready"]) == set(selected)
    assert post(client, "/notes/batch", library_id=library, batch_id=batch["batch_id"],
                note_ids=batch["ready"]).status_code == 200
    change = read(path + "/structure")["items"][0]
    assert change["batch_id"] == batch["batch_id"] and change["field"] == "tag_ids"
    title = "renamed" if rename else first["title"]
    later = client.patch(
        path + "/metadata", json=command(read(path), title=title, remark="later")
    ).json()["data"]
    undo = command(later, event_id=change["event_id"], field="tag_ids",
                   expected_tree_revision=later["tree_revision"])
    url = path + "/structure/undo"
    restored = client.post(url, json=undo).json()["data"]
    saved = snapshot(db)
    assert client.post(url, json=undo).json()["data"] == restored and snapshot(db) == saved
    assert restored["remark"] == "later" and restored["title"] == title
    assert restored["markdown"] == first["markdown"] == "original"
    assert restored["content_hash"] == later["content_hash"] == content_hash(title, "original")
    if not rename:
        assert restored["content_hash"] == first["content_hash"]
    assert not restored["tags"] and read(other_path)["tags"] == ["batch"]
    shared = read(task)
    assert shared["note_ids"] == sorted(selected)
    for note in selected:
        assert read("/api/v1/tasks?note_id=" + note)["items"][0]["id"] == shared["id"]
    with db.engine.connect() as conn:
        delta = conn.execute(
            select(events.c.delta).where(events.c.operation_id == undo["operation_id"])
        ).scalar_one()
    for key in ("event_id", "batch_id", "operation_id"):
        assert delta["undo_of"][key] == change[key]
