"""Cross-module acceptance checks using synthetic data and real MySQL transactions."""

from sqlalchemy import select
from app.core.types import uid
from app.modules.tasks.schema import task_links
from app.worker.main import run_once
from test_notes import post


def test_deleted_note_does_not_prevent_editing_linked_task(client, db):
    nid = post(client, "/notes", title="临时资料").json()["data"]["id"]
    tid = post(client, "/tasks", title="继续处理", note_ids=[nid]).json()["data"]["id"]
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    assert run_once(db)
    task = client.get("/api/v1/tasks").json()["data"]["items"][0]
    assert task["id"] == tid and task["revision"] == "2"
    with db.engine.connect() as conn:
        assert conn.scalar(select(task_links.c.is_broken).where(task_links.c.task_id == tid))
    result = client.put(
        f"/api/v1/tasks/{tid}",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": task["revision"],
            "title": "资料删除后仍能编辑",
            "note_ids": [nid],
        },
    )
    assert result.status_code == 200, result.text
    assert client.get("/api/v1/tasks").json()["data"]["items"][0]["title"] == "资料删除后仍能编辑"
    assert post(client, "/tasks", title="新建不得关联失效笔记", note_ids=[nid]).status_code == 410


def test_replayed_metadata_cannot_report_success_for_deleted_note(client):
    nid = post(client, "/notes").json()["data"]["id"]
    command = dict(
        operation_id=uid(), library_epoch=client.epoch, expected_revision="1", value=True
    )
    assert client.put(f"/api/v1/notes/{nid}/pin", json=command).status_code == 200
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    post(client, "/deletions", preview_token=preview["preview_token"])
    result = client.put(f"/api/v1/notes/{nid}/pin", json=command)
    assert result.status_code == 410 and result.json()["error"]["code"] == "NOTE_DELETED"


def test_attachment_limit_is_rechecked_before_finalization(client):
    nid = post(client, "/notes").json()["data"]["id"]
    upload = post(
        client,
        "/uploads",
        note_id=nid,
        category="attachment",
        file_name="boundary.txt",
        expected_bytes=4,
    ).json()["data"]["upload_id"]
    assert (
        client.put(
            f"/api/v1/uploads/{upload}/body",
            content=b"data",
            headers={
                "content-type": "application/octet-stream",
                "x-library-epoch": client.epoch,
            },
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v1/settings/attachment_max_bytes",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "0",
                "value": 1,
            },
        ).status_code
        == 200
    )
    result = post(client, f"/uploads/{upload}/complete")
    assert result.status_code == 413
    assert client.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"] == []
    assert (
        client.put(
            "/api/v1/settings/attachment_max_bytes",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "1",
                "value": 4,
            },
        ).status_code
        == 200
    )
    aid = post(client, f"/uploads/{upload}/complete").json()["data"]["asset_id"]
    assert client.get(f"/api/v1/assets/{aid}/download").content == b"data"
