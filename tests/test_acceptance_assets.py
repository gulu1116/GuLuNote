"""Upload fault injection and cancellation against real database/file state."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path
from sqlalchemy import select
from app.core.types import uid
from app.modules.assets.schema import uploads, assets
from app.worker.main import run_once
from test_notes import post


def upload(client, size=7):
    note = post(client, "/notes").json()["data"]["id"]
    result = post(
        client,
        "/uploads",
        note_id=note,
        category="image",
        file_name="sample.img",
        expected_bytes=size,
    ).json()["data"]
    return note, result["upload_id"]


def body(client, upload_id):
    return client.put(
        f"/api/v1/uploads/{upload_id}/body",
        content=b"picture",
        headers={
            "content-type": "application/octet-stream",
            "x-library-epoch": client.epoch,
        },
    )


def test_mixed_asset_owners_reject_entire_save_and_allow_retry(client):
    def original(upload_id):
        assert body(client, upload_id).status_code == 200
        return post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]

    nid, first = upload(client)
    one = original(first)
    second = post(client, "/uploads", note_id=nid, category="image", file_name="second.img",
                  expected_bytes=7).json()["data"]["upload_id"]
    two = original(second)
    foreign = original(upload(client)[1])
    path = f"/api/v1/notes/{nid}"
    note = client.get(path).json()["data"]
    data = dict(operation_id=uid(), library_epoch=client.epoch, library_id=note["library_id"],
                edit_token=note["edit_token"], base_revision=note["revision"],
                base_content_hash=note["content_hash"], writer_id=uid(), client_seq="1",
                save_kind="manual", title="合成资料")
    text = f"![a](asset:{one}) ![b](asset:{two}) ![a](asset:{one})"
    rejected = client.put(path + "/content", json=dict(data, markdown=text + f" ![c](asset:{foreign})"))
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "ASSET_NOT_READY"
    assert client.get(path).json()["data"] == note
    assert not client.get(path + "/versions").json()["data"]["items"]
    accepted = client.put(path + "/content", json=dict(data, markdown=text))
    assert accepted.status_code == 200 and accepted.json()["data"]["snapshot_created"]
    assert client.get(path).json()["data"]["markdown"] == text
    assert sorted(a["id"] for a in client.get(path + "/assets").json()["data"]["items"]) == sorted([one, two])


def test_asset_info_for_paste_checks_owner_and_excludes_storage_details(client):
    from test_note_recovery import scope

    note, upload_id = upload(client)
    assert body(client, upload_id).is_success
    aid = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
    row = client.get(f"/api/v1/notes/{note}").json()["data"]
    assert client.put(
        f"/api/v1/notes/{note}/content",
        json=dict(
            scope(row), operation_id=uid(), writer_id=uid(), client_seq="1",
            base_revision=row["revision"], base_content_hash=row["content_hash"],
            title=row["title"], markdown=f"![图](asset:{aid})", save_kind="auto",
        ),
    ).is_success
    path = f"/api/v1/assets/{aid}"
    assert client.get(path).json()["data"] == {
        "id": aid,
        "owner_note_id": note,
        "original_name": "sample.img",
        "mime": "application/octet-stream",
    }
    preview = post(client, "/deletion-previews", target_type="note", target_id=note).json()["data"]
    result = post(client, "/deletions", preview_token=preview["preview_token"])
    assert result.is_success, result.json().get("error", {}).get("code")
    assert client.get(path).status_code == client.get(path + "/download").status_code == 410


def test_cancelled_upload_cannot_be_republished_by_late_receiver(client, db, monkeypatch):
    from app.modules.assets import routes

    note, upload_id = upload(client)
    entered, release = Event(), Event()
    original = routes.internal

    def delayed(database, epoch, action):
        if action.__name__ == "finish":
            entered.set()
            assert release.wait(5)
        return original(database, epoch, action)

    monkeypatch.setattr(routes, "internal", delayed)
    with ThreadPoolExecutor(1) as pool:
        receiver = pool.submit(body, client, upload_id)
        try:
            assert entered.wait(5)
            assert post(client, f"/uploads/{upload_id}/cancel").status_code == 200
        finally:
            release.set()
        assert receiver.result().status_code == 409
    with db.engine.connect() as c:
        assert c.scalar(select(uploads.c.state).where(uploads.c.id == upload_id)) == "cancelled"
    assert client.get(f"/api/v1/notes/{note}/assets").json()["data"]["items"] == []
    assert post(client, f"/uploads/{upload_id}/complete").status_code == 422


def test_retry_after_file_rename_reuses_reserved_asset(client, db, monkeypatch):
    from app.modules.assets import service

    note, upload_id = upload(client)
    assert body(client, upload_id).status_code == 200
    with db.engine.connect() as c:
        asset_id = c.scalar(select(uploads.c.reserved_asset_id).where(uploads.c.id == upload_id))
    original = service.durable_replace

    def interrupted(source, destination):
        original(source, destination)
        destination = Path(destination)
        if destination.name == "original" and destination.parent.name == asset_id:
            raise OSError("synthetic failure after durable file rename")

    with monkeypatch.context() as patch:
        patch.setattr(service, "durable_replace", interrupted)
        assert post(client, f"/uploads/{upload_id}/complete").status_code == 503
    with db.engine.connect() as c:
        assert c.scalar(select(assets.c.id).where(assets.c.id == asset_id)) is None
        assert c.scalar(select(uploads.c.state).where(uploads.c.id == upload_id)) == "received"
    assert post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"] == asset_id
    assert client.get(f"/api/v1/assets/{asset_id}/download").content == b"picture"
    assert len(client.get(f"/api/v1/notes/{note}/assets").json()["data"]["items"]) == 1


def test_history_pruning_keeps_latest_checkpoints_and_referenced_image(client, db):
    from test_workspace import preview, batch

    note, upload_id = upload(client)
    assert body(client, upload_id).status_code == 200
    asset_id = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
    writer = uid()
    for i in range(20):
        original = client.get(f"/api/v1/notes/{note}").json()["data"]
        assert (
            client.put(
                f"/api/v1/notes/{note}/content",
                json={
                    "operation_id": uid(),
                    "library_epoch": client.epoch,
                    "writer_id": writer,
                    "library_id": original["library_id"],
                    "edit_token": original["edit_token"],
                    "base_content_hash": original["content_hash"],
                    "client_seq": str(i + 1),
                    "base_revision": str(i + 1),
                    "save_kind": "manual",
                    "title": "保留历史",
                    "markdown": f"版本{i:02}\n![图片](asset:{asset_id})",
                },
            ).status_code
            == 200
        )
    assert (
        client.put(
            "/api/v1/settings/version_limit",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "0",
                "value": 5,
            },
        ).status_code
        == 409
    )
    saved = batch(client, preview(client, {"version_limit": 5}))
    assert len(saved["job_ids"]) == 1
    for _ in range(30):
        if not run_once(db):
            break
    versions = client.get(f"/api/v1/notes/{note}/versions").json()["data"]["items"]
    assert len(versions) == 5
    content = [
        client.get(f"/api/v1/notes/{note}/versions/{v['id']}").json()["data"] for v in versions
    ]
    assert {v["markdown"].splitlines()[0] for v in content} == {
        f"版本{i:02}" for i in range(15, 20)
    }
    assert client.get(f"/api/v1/assets/{asset_id}/download").content == b"picture"


def test_thumbnail_recovers_from_cold_helper_timeout_without_losing_original(client, db, monkeypatch):
    import io
    import subprocess
    from PIL import Image
    from app.modules.assets import service

    image = io.BytesIO()
    Image.new("RGB", (1200, 800), "#265b42").save(image, "PNG")
    content = image.getvalue()
    note, upload_id = upload(client, len(content))
    assert client.put(f"/api/v1/uploads/{upload_id}/body", content=content,
                      headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch}).status_code == 200
    asset = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
    original = service.limited_run
    calls = []

    def cold_start(command, **options):
        calls.append(command)
        if len(calls) == 1:
            Path(command[-1]).write_bytes(b"interrupted output")
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return original(command, **options)

    monkeypatch.setattr(service, "limited_run", cold_start)
    assert run_once(db)
    response = client.get(f"/api/v1/assets/{asset}/thumbnail")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as thumbnail:
        assert thumbnail.size == (1024, 683)
    assert client.get(f"/api/v1/assets/{asset}/download").content == content
    assert len(calls) == 2


def test_invalid_image_is_not_retried_as_a_helper_startup_failure(client, db, monkeypatch):
    from app.modules.assets import service

    note, upload_id = upload(client)
    assert body(client, upload_id).status_code == 200
    post(client, f"/uploads/{upload_id}/complete")
    original, calls = service.limited_run, []

    def decode(command, **options):
        calls.append(command)
        return original(command, **options)

    monkeypatch.setattr(service, "limited_run", decode)
    assert run_once(db)
    rows = client.get(f"/api/v1/notes/{note}/assets").json()["data"]["items"]
    assert rows[0]["thumbnail_status"] == "unsupported" and len(calls) == 1


def test_deleting_a_folder_never_confuses_sibling_asset_owners(client, db):
    from sqlalchemy import delete
    from app.modules.assets.schema import refs
    from app.modules.notes.schema import versions
    from test_note_recovery import scope
    from test_trash_retention import drain

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="owners").json()["data"]["id"]
    ids = []
    for name in ("first", "second"):
        nid = post(client, "/notes", folder_id=folder, title=name).json()["data"]["id"]
        upload_id = post(client, "/uploads", note_id=nid, category="image", file_name=name + ".png",
                         expected_bytes=7).json()["data"]["upload_id"]
        assert body(client, upload_id).is_success
        aid = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
        path = f"/api/v1/notes/{nid}"
        note = client.get(path).json()["data"]
        assert client.put(path + "/content", json=dict(
            **scope(note), operation_id=uid(), base_revision=note["revision"], title=name,
            base_content_hash=note["content_hash"], writer_id=uid(), client_seq="1",
            save_kind="manual", markdown=f"![own](asset:{aid})")).is_success
        ids.append((nid, aid))
    (first, aid), (second, other) = ids
    with db.engine.connect() as conn:
        foreign = conn.scalar(select(versions.c.id).where(versions.c.note_id == second))
        assert foreign and conn.scalar(select(versions.c.id).where(versions.c.note_id == first))

    def purge():
        preview = post(client, "/deletion-previews", target_type="folder", target_id=folder).json()["data"]
        return post(client, "/deletions", preview_token=preview["preview_token"])

    for kind, owner in (("current", second), ("version", foreign), ("export", uid())):
        with db.engine.begin() as conn:
            conn.execute(refs.insert().values(asset_id=aid, ref_kind=kind, ref_owner_id=owner))
        refused = purge()
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "ASSET_IN_USE"
        for nid, asset in ids:
            assert client.get(f"/api/v1/notes/{nid}").json()["data"]["markdown"] == f"![own](asset:{asset})"
            assert client.get(f"/api/v1/assets/{asset}/download").content == b"picture"
        with db.engine.begin() as conn:
            conn.execute(delete(refs).where(refs.c.asset_id == aid, refs.c.ref_kind == kind,
                                            refs.c.ref_owner_id == owner))
    assert purge().is_success
    drain(db)
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(assets.c.id).where(assets.c.state == "deleted"))) == {aid, other}
