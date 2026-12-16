from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.types import uid
from app.core.errors import Problem
from app.infrastructure.schema import metadata, libraries
from app.main import create_app
from app.modules.notes import service


def scope(row):
    return {k: row[k] for k in ("library_epoch", "library_id", "edit_token", "authorization_version")}


def test_recovery(db):
    with TestClient(create_app(db.config, management=True)) as c:
        def connect():
            boot = c.get("/api/v1/bootstrap").json()["data"]
            c.headers["x-csrf-token"] = boot["csrf_token"]
            return {k: boot[k] for k in ("library_epoch", "library_id")}

        origin = connect()
        url = "/api/v1/notes"
        first = c.post(url, json=dict(origin, operation_id=uid(), title=" A ")).json()["data"]
        url += "/" + first["id"]
        writer = uid()

        def read():
            return c.get(url).json()["data"]

        def save(row, seq, kind="auto"):
            return dict(scope(row), operation_id=uid(), base_content_hash=row["content_hash"],
                        base_revision=row["revision"], writer_id=writer, client_seq=str(seq),
                        title="A", markdown=str(seq), save_kind=kind)

        def state():
            with db.engine.connect() as conn:
                return {name: conn.execute(select(table)).all() for name, table in metadata.tables.items()}

        assert first == read() and first["title"] == "A"
        a = save(first, 1, "manual")
        result = c.put(url + "/content", json=a).json()["data"]
        for i in range(2, 32):
            assert c.put(url + "/content", json=save(read(), i)).status_code == 200
        before = state()
        assert c.put(url + "/content", json=a).json()["data"] == result
        assert c.put(url + "/content", json=dict(a, markdown="bad")).status_code == 409
        assert c.put(url + "/content", json=save(result, 32)).status_code == 409
        assert before == state()
        row = read()
        patch = dict(scope(row), operation_id=uid(), title="T", expected_revision=row["revision"],
                     new_tag_names=["Tag", "tag"], expected_tree_revision=row["tree_revision"])
        assert c.patch(url + "/metadata", json=dict(patch, target_folder_id=uid())).status_code >= 400
        assert before == state()
        edited = c.patch(url + "/metadata", json=patch).json()["data"]
        assert edited == read() and edited["tags"] == ["Tag"] and edited["title"] == "T"

        def preview():
            row = read()
            body = dict(scope(row), operation_id=uid(), current_revision=row["revision"],
                        version_id=result["snapshot_id"])
            token = c.post(url + "/restore-preview", json=body).json()["data"]["preview_token"]
            return dict(body, operation_id=uid(), preview_token=token)

        stale = preview()
        assert c.put(url + "/content", json=save(read(), 32)).status_code == 200
        assert c.post(url + "/restore", json=stale).status_code == 409
        restore = preview()
        before = state()

        def fail(*args):
            raise Problem("TEST_FAILURE", "Snapshot failure")

        service.version_hooks.append(fail)
        try:
            assert c.post(url + "/restore", json=restore).status_code == 409
            assert before == state()
        finally:
            service.version_hooks.remove(fail)
        restored = c.post(url + "/restore", json=restore).json()["data"]
        assert restored["markdown"] == "1" and restored["tags"] == ["Tag"]
        assert c.post(url + "/restore", json=restore).json()["data"] == restored
        history = c.get(url + "/versions").json()["data"]["items"]
        assert [r["kind"] for r in history] == ["before_restore", "manual"]
        assert all("markdown" not in r and r["library_epoch"] == origin["library_epoch"] for r in history)
        params = dict(note_ids=first["id"], include_versions="false")
        bundle = c.get("/api/v1/sync/note-bundles", params=params).json()["data"]
        assert not bundle["versions"] and bundle["notes"][0]["edit_token"] == restored["edit_token"]
        assert c.get(url + "/versions/" + history[0]["id"]).json()["data"]["markdown"] == "32"
        with db.engine.begin() as conn:
            from app.infrastructure.uow import locked_tx
            from app.modules.notes.history_limit import rotate
            rotate(locked_tx(db, conn), first["id"], 0)
            from app.modules.notes.schema import previews, versions
            assert len(conn.execute(select(versions).where(versions.c.note_id == first["id"])).all()) == 2
            conn.execute(update(previews).where(previews.c.target_id == first["id"]).values(expires_at=service.now()))
            rotate(locked_tx(db, conn), first["id"], 0)
        assert [r["kind"] for r in c.get(url + "/versions").json()["data"]["items"]] == ["before_restore"]
        for switch in (False, True):
            stale = read()
            with db.engine.begin() as conn:
                conn.execute(update(libraries).values(epoch=uid()))
                if switch:
                    lid = uid()
                    conn.execute(update(libraries).values(id=lid))
                    for table in metadata.tables.values():
                        if "library_id" in table.c:
                            conn.execute(update(table).values(library_id=lid))
            fresh = connect()
            assert stale["state_hash"] == read()["state_hash"]
            before = state()
            for proof in (fresh, scope(stale), {**scope(stale), **fresh}):
                for method, path, body in [
                    (c.put, "/content", {k: v for k, v in save(stale, 33).items() if k not in scope(stale)}),
                    (c.patch, "/metadata", dict(new_tag_names=["bad"])),
                    (c.put, "/title", dict(title="bad")),
                    (c.post, "/move", dict(target_folder_id=uid())),
                    (c.put, "/tags", dict(tag_ids=[])),
                ]:
                    if path != "/content":
                        body["expected_revision"] = stale["revision"]
                    reply = method(url + path, json={**proof, **body, "operation_id": uid()})
                    assert reply.status_code == 409, (path, reply.text)
                    assert state() == before
            print("30-case isolation matrix", switch, "15 rejections, all rows unchanged")


def test_create_at_section_root(client, db):
    from app.modules.notes.schema import notes
    boot = client.get("/api/v1/bootstrap").json()["data"]
    client.headers["x-csrf-token"] = boot["csrf_token"]
    root = next(r["root_folder_id"] for r in boot["sections"] if r["code"] == "work")
    body = dict(library_id=boot["library_id"], library_epoch=client.epoch, operation_id=uid(),
                folder_id=root, title="   ", markdown="")
    path = "/api/v1/notes"
    created = client.post(path, json=body).json()["data"]
    assert client.post(path, json=body).json()["data"] == created
    assert client.get(path+"/"+created["id"]).json()["data"] == created
    assert created["title"] == "未命名笔记" and created["folder_id"] == root
    assert not created["is_favorite"] and not created["is_pinned"]
    with db.engine.connect() as conn:
        assert conn.scalars(select(notes.c.id).where(notes.c.folder_id == root)).all() == [created["id"]]
