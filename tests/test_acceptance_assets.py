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
    note, upload_id = upload(client)
    assert body(client, upload_id).status_code == 200
    asset_id = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
    writer = uid()
    for i in range(20):
        assert (
            client.put(
                f"/api/v1/notes/{note}/content",
                json={
                    "operation_id": uid(),
                    "library_epoch": client.epoch,
                    "writer_id": writer,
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
        == 200
    )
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
