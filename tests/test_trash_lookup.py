from sqlalchemy import select
from app.core.types import uid
from app.infrastructure.schema import events, heads
from app.modules.catalog.schema import closure, folders
from app.modules.notes.schema import notes
from api_client import post
from trash_commands import recycle, restore_group


def lookup(client, row, **changes):
    query = dict(note_id=row["id"], library_id=row["library_id"], library_epoch=row["library_epoch"])
    result = client.get("/api/v1/trash", params={**query, **changes})
    assert result.status_code == 200
    data = result.json()["data"]
    assert set(data) == {"group"}
    return data["group"]


def test_trash_groups_keep_member_scope_ties_and_restore_fields(client, db, sql_calls):
    from datetime import datetime
    from sqlalchemy import update

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="稿件").json()["data"]["id"]
    child = post(client, "/notes", title="附录", folder_id=folder).json()["data"]
    body = "保留原文\n" * 2000
    note = post(client, "/notes", title="原稿", markdown=body).json()["data"]
    assert recycle(client, "folder", folder, "1").status_code == 200
    assert recycle(client, "note", note["id"], "1").status_code == 200
    time = datetime(2026, 11, 17, 4, 6, 1, 123000)
    with db.engine.begin() as conn:
        for table in (notes, folders):
            conn.execute(update(table).where(table.c.state == "trashed").values(trashed_at=time))
    common = dict(trashed_at="2026-11-17T04:06:01.123000Z", revision="2",
                  library_epoch=client.epoch, library_id=note["library_id"])
    expected = [
        dict(common, id=note["id"], kind="note", title="原稿"),
        dict(common, id=folder, kind="folder", title="稿件"),
    ]
    for query, rows in [("", expected), ("?kind=note", expected[:1]), ("?kind=folder", expected[1:])]:
        sql_calls.clear()
        data = client.get("/api/v1/trash" + query).json()
        assert data["data"] == {"items": rows} and set(data["meta"]) == {"request_id"}
        assert sum("FROM libraries" in q for q in sql_calls) == 1
        assert all("notes.markdown" not in q for q in sql_calls)
    assert lookup(client, child) == {"kind": "folder", "id": folder}
    for row in expected:
        assert restore_group(client, row["kind"], row["id"], row["revision"]).status_code == 200
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"] == body
    assert client.get("/api/v1/notes/" + child["id"]).json()["data"]["folder_id"] == folder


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
        assert "gulunote_session" not in anonymous.cookies
        boot = "/api/v1/bootstrap"
        token = anonymous.get(boot).json()["data"]["csrf_token"]
        assert token == anonymous.cookies.get("gulunote_session")
        assert anonymous.get(boot).json()["data"]["csrf_token"] == token
        assert lookup(anonymous, row) == {"kind": "note", "id": nid}
    assert restore_group(client, "note", nid, "2").status_code == 200
    assert lookup(client, row) is None
    assert recycle(client, "folder", parent, "1").status_code == 200
    unavailable()
    assert lookup(client, row) == lookup(client, other) == {"kind": "folder", "id": parent}
    groups = client.get("/api/v1/trash").json()["data"]["items"]
    assert parent in {g["id"] for g in groups} and nid not in {g["id"] for g in groups}
    assert restore_group(client, "folder", parent, "2").status_code == 200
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


def test_independent_trash_group_on_parent_relocation(client, db):
    sections = {s["code"]:s for s in client.get("/api/v1/sections").json()["data"]["items"]}
    cases = []
    for section in ("work", "study", "inbox"):
        def folder(parent):
            return post(client, "/folders", parent_id=parent, name=uid()).json()["data"]["id"]

        original = sections["work"]["root_folder_id"]
        parent = folder(original)
        nested = folder(parent)
        dest = folder(sections[section]["root_folder_id"])
        row = post(client, "/notes", folder_id=nested, title="independent", markdown=uid()).json()["data"]
        nid = row["id"]
        sibling = post(client, "/notes", folder_id=nested, title="group member").json()["data"]
        assert client.put("/api/v1/notes/"+nid+"/favorite", json=dict(
            library_id=row["library_id"], library_epoch=client.epoch, operation_id=uid(),
            value=True, edit_token=row["edit_token"], expected_revision="1")).status_code == 200

        def snapshot():
            with db.engine.connect() as c:
                note = c.execute(select(notes).where(notes.c.id == nid)).mappings().one()
                root = c.execute(select(folders).where(folders.c.id == parent)).mappings().one()
                path = c.execute(select(closure.c.ancestor_id).where(
                    closure.c.descendant_id == nested).order_by(closure.c.depth)).scalars().all()
                version = c.scalar(select(heads.c.authorization_version).where(heads.c.library_id == row["library_id"]))
                history = c.execute(select(events.c.before_revision, events.c.after_revision, events.c.delta)
                                    .where(events.c.entity_id == nid, events.c.action == "recover")).all()
                return note, root, path, version, history

        def changes(cursor):
            page = client.get("/api/v1/sync/changes", params={"cursor":cursor}).json()["data"]
            return page["next_cursor"], [(r["entity_id"], r["revision"]) for r in page["items"]]

        assert recycle(client, "note", nid, "2").status_code == 200
        assert lookup(client, row) == {"kind":"note","id":nid}
        assert recycle(client, "folder", parent, "1").status_code == 200
        assert lookup(client, row) == {"kind":"note","id":nid}
        assert lookup(client, sibling) == {"kind":"folder","id":parent}
        before, old_root, old_path, auth, history = snapshot()
        assert old_root.state == "trashed" and old_path == [nested, parent, original] and not history
        cursor = client.get("/api/v1/sync/catalog?partial=true").json()["data"]["start_cursor"]
        assert restore_group(client, "folder", parent, "2",
                    target_folder_id=dest).status_code == 200
        changed, restored, path, permission, history = snapshot()
        diff = sorted(k for k in changed if changed[k] != before[k])
        assert path == [nested, parent, dest, sections[section]["root_folder_id"]]
        assert restored.state == "active" and restored.parent_id == dest
        assert restored.section_id == sections[section]["id"] and permission == auth
        assert changed.state == "trashed" and changed.trash_group_id == nid and not history
        assert lookup(client, row) == {"kind":"note","id":nid}
        assert lookup(client, sibling) is None
        assert client.get("/api/v1/notes/"+nid).status_code == 410
        cursor, notified = changes(cursor)
        assert [v for i,v in notified if i == nid] == []
        assert [v for i,v in notified if i == sibling["id"]] == ["4"]
        assert [v for i,v in notified if i == parent] == ["4"]
        assert restore_group(client, "note", nid, str(changed.revision)).status_code == 200
        final, _, final_path, _, events_after = snapshot()
        assert final.state == "active" and final.folder_id == nested and final.trash_group_id is None
        assert final_path == path and lookup(client, row) is None
        assert final.is_favorite == (section != "inbox")
        cursor, notified = changes(cursor)
        assert notified == [(nid, str(final.revision))]
        event, = events_after
        assert (event.before_revision, event.after_revision) == (changed.revision, final.revision)
        assert event.delta == dict(group=nid, previous_parent=nested, destination=nested)
        bundle, = client.get("/api/v1/sync/note-bundles", params={"note_ids":nid}).json()["data"]["notes"]
        assert bundle["revision"] == str(final.revision) and bundle["markdown"] == row["markdown"]
        print("independent", section, "changed fields", diff, "revision", before.revision, changed.revision,
              final.revision, "favorite", before.is_favorite, changed.is_favorite, final.is_favorite,
              "groups intact auth", auth, permission, "notifications 0+1 recover 0+1")
        cases.append(diff)
    assert cases == [[], [], []]
