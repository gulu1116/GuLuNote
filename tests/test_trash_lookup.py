from sqlalchemy import select
from app.core.types import uid
from app.infrastructure.schema import events, heads
from app.modules.catalog.schema import closure, folders
from app.modules.notes.schema import notes
from test_notes import post
from test_note_lifecycle import recycle


def lookup(client, row, **changes):
    query = dict(note_id=row["id"], library_id=row["library_id"], library_epoch=row["library_epoch"])
    result = client.get("/api/v1/trash", params={**query, **changes})
    assert result.status_code == 200
    data = result.json()["data"]
    assert set(data) == {"group"}
    return data["group"]


def test_trash_lookup(client, db):
    from app.worker.main import run_once
    from fastapi.testclient import TestClient
    from app.main import create_app
    roots = client.get("/api/v1/sections").json()["data"]["items"]
    parent = post(client, "/folders", parent_id=roots[0]["root_folder_id"], name=uid()).json()["data"]["id"]
    child = post(client, "/folders", parent_id=parent, name=uid()).json()["data"]["id"]
    row, other = [post(client, "/notes", folder_id=child, title="same", markdown=uid()).json()["data"]
                  for _ in range(2)]
    nid = row["id"]
    assert child not in [f["id"] for f in client.get("/api/v1/sync/catalog?partial=true").json()["data"]["folders"]]
    url = "/api/v1/notes/"+nid
    assert client.get(url).json()["data"]["markdown"] == row["markdown"]
    assert lookup(client, row) is None

    def unavailable():
        assert client.get(url).status_code == 410
        params = {"note_ids": nid}
        assert client.get("/api/v1/sync/note-bundles", params=params).json()["data"]["notes"] == []
        assert client.get("/api/v1/sync/entities", params=params).json()["data"]["items"] == [
            {"id": nid, "state": "deleted"}]

    assert recycle(client, "note", nid, "1").status_code == 200
    unavailable()
    assert lookup(client, row) == {"kind": "note", "id": nid}
    assert lookup(client, other) is None
    for wrong in (dict(note_id=uid()), dict(library_id=uid()), dict(library_epoch=uid())):
        assert lookup(client, row, **wrong) is None
    assert client.get("/api/v1/trash", params={"note_id":nid}).json()["data"] == {"group":None}
    with TestClient(create_app(db.config, management=True)) as anonymous:
        assert lookup(anonymous, row) is None
    assert post(client, "/trash/note/"+nid+"/restore", expected_revision="2").status_code == 200
    assert lookup(client, row) is None
    assert recycle(client, "folder", parent, "1").status_code == 200
    unavailable()
    assert lookup(client, row) == lookup(client, other) == {"kind": "folder", "id": parent}
    groups = client.get("/api/v1/trash").json()["data"]["items"]
    assert parent in {g["id"] for g in groups} and nid not in {g["id"] for g in groups}
    assert post(client, "/trash/folder/"+parent+"/restore", expected_revision="2").status_code == 200
    assert lookup(client, row) is None
    current = client.get(url).json()["data"]
    assert current["id"] == nid and current["markdown"] == row["markdown"]
    assert recycle(client, "note", nid, current["revision"]).status_code == 200
    preview = post(client, "/trash/previews", target_type="note", target_id=nid).json()["data"]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    unavailable()
    assert lookup(client, row) is None
    assert run_once(db)
    unavailable()
    assert lookup(client, row) is None
    with db.engine.connect() as c:
        assert not c.scalar(select(notes.c.id).where(notes.c.id == nid))
    print("lookup inactive body 410/[]/deleted; single, folder, restored, anonymous, wrong epoch and purge verified")
