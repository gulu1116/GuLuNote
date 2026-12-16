from app.core.types import uid


from sqlalchemy import select
from app.infrastructure.schema import events


def test_structure(client, db):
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
        return client.get(path+"/structure").json()["data"]["items"]

    def undo(change):
        return command(row, event_id=change["event_id"], field=change["field"],
                       expected_tree_revision=row["tree_revision"])

    row = client.patch(path+"/metadata",json=command(row,title="A",new_tag_names=["test"])).json()["data"]
    first = {item["field"]:item for item in history()}
    assert set(first) == {"title", "tag_ids"}
    stale = undo(first["tag_ids"])
    for name in ["B","A"]:
        row = client.patch(path+"/metadata",json=command(row,title=name)).json()["data"]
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
        assert client.put(path+"/"+flag,json=command(row,value=True)).status_code == 200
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
