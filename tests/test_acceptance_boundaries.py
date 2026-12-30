"""Cross-module acceptance checks using synthetic data and real MySQL transactions."""

from sqlalchemy import select
from app.core.types import uid
from app.modules.tasks.schema import task_links
from app.worker.main import run_once
from api_client import post
from settings_commands import configure


def test_http_failures_keep_status_details_retry_and_request_id(client, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    def error(reply, status, code, message, *, retry=False, **details):
        assert reply.status_code == status
        assert reply.headers["X-Content-Type-Options"] == "nosniff"
        assert reply.json() == {
            "error": dict(code=code, message=message, retryable=retry, details=details),
            "meta": {"request_id": reply.headers["X-Request-ID"]},
        }

    url = "/api/v1/notes"
    error(client.post(url, json={}, headers={"X-CSRF-Token": ""}),
          403, "CSRF_FAILED", "会话已过期，请重新连接")
    error(client.post(url, content=b"{}"), 415, "INVALID_CONTENT_TYPE", "请求格式不正确")
    error(client.post(url, json={}), 422, "INVALID_INPUT", "输入字段不符合要求",
          fields=["body.operation_id", "body.library_epoch"])

    def unavailable(*args):
        raise SQLAlchemyError("internal details")

    monkeypatch.setattr(client.app.state.db, "verify_identity", unavailable)
    error(client.get("/api/v1/sections"), 503, "SERVICE_UNAVAILABLE",
          "数据库暂不可用，请保留草稿后重试", retry=True)


def test_epoch_reads_keep_response_headers_and_maintenance_guards(client, monkeypatch):
    from app.core.errors import Problem

    nid = post(client, "/notes", title="只读").json()["data"]["id"]
    cid = post(client, "/resources/clips", excerpt="保留").json()["data"]["id"]
    paths = [
        "/captures", "/day-records/2026-12-28", f"/day-records/by-note/{nid}",
        "/periods/week/2026-12-28", "/reports", "/reports/week",
        "/reports/time?start=2026-12-28&end=2026-12-28",
        "/resources", f"/resources/clips/{cid}", f"/writing/{nid}", "/maintenance/check",
    ]
    for path in paths:
        result = client.get("/api/v1" + path)
        assert result.status_code == 200, path
        meta = result.json()["meta"]
        assert meta["library_epoch"] == client.epoch and meta["request_id"]
        assert result.headers["X-Operation-Replayed"] == "false"
        assert result.headers["Cache-Control"] == "no-store"

    def unavailable():
        raise Problem("MAINTENANCE", "Maintenance pending", 423, True)

    monkeypatch.setattr(client.app.state.db.gate, "shared", unavailable)
    for path in paths:
        result = client.get("/api/v1" + path)
        assert result.status_code == 423, path
        error = result.json()["error"]
        assert error["code"] == "MAINTENANCE" and error["retryable"] is True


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
            "edit_token": task["edit_token"],
            "library_id": task["library_id"],
            "title": "资料删除后仍能编辑",
            "note_ids": [nid],
        },
    )
    assert result.status_code == 200, result.text
    assert client.get("/api/v1/tasks").json()["data"]["items"][0]["title"] == "资料删除后仍能编辑"
    assert post(client, "/tasks", title="新建不得关联失效笔记", note_ids=[nid]).status_code == 410


def test_replayed_metadata_cannot_report_success_for_deleted_note(client):
    note = post(client, "/notes").json()["data"]
    nid = note["id"]
    command = dict(
        library_id=note["library_id"], edit_token=note["edit_token"],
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
    configure(client, attachment_max_bytes=1)
    result = post(client, f"/uploads/{upload}/complete")
    assert result.status_code == 413
    assert client.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"] == []
    configure(client, attachment_max_bytes=4)
    aid = post(client, f"/uploads/{upload}/complete").json()["data"]["asset_id"]
    assert client.get(f"/api/v1/assets/{aid}/download").content == b"data"


def test_video_policy_is_enforced_and_configurable(client):
    nid = post(client, "/notes").json()["data"]["id"]
    command = dict(
        note_id=nid,
        category="attachment",
        file_name="clip.MOV",
        declared_mime="video/quicktime",
        expected_bytes=0,
    )
    result = post(client, "/uploads", **command)
    assert result.status_code == 422 and result.json()["error"]["code"] == "VIDEO_FORMAT_DISABLED"
    configure(client, video_extensions=[".mp4", ".webm", ".mov"])
    upload = post(client, "/uploads", **command).json()["data"]["upload_id"]
    assert (
        client.put(
            f"/api/v1/uploads/{upload}/body",
            content=b"",
            headers={
                "content-type": "application/octet-stream",
                "x-library-epoch": client.epoch,
            },
        ).status_code
        == 200
    )
    configure(client, video_extensions=[".mp4"])
    assert post(client, f"/uploads/{upload}/complete").status_code == 422
    assert client.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"] == []
    assert (
        post(
            client, "/uploads", **{**command, "file_name": "code.ts", "declared_mime": "text/plain"}
        ).status_code
        == 200
    )


def test_storage_reports_files_and_database_and_does_not_hide_errors(client, db, monkeypatch):
    from app.modules.assets import storage

    path = db.asset_root / "acceptance-storage"
    path.parent.mkdir(parents=True, exist_ok=True)
    before = client.get("/api/v1/storage/usage").json()["data"]
    try:
        path.write_bytes(b"known bytes")
        after = client.get("/api/v1/storage/usage").json()["data"]
        assert after["attachment_bytes"] - before["attachment_bytes"] == len(b"known bytes")
        assert after["database_estimated_bytes"] > 0
        assert after["total_estimated_bytes"] == sum(
            after[key]
            for key in ("attachment_bytes", "other_file_bytes", "database_estimated_bytes")
        )

        def unreadable(*args, **kwargs):
            raise PermissionError("synthetic unreadable directory")

        monkeypatch.setattr(storage.os, "walk", unreadable)
        failed = client.get("/api/v1/storage/usage")
        assert failed.status_code == 503
        assert failed.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    finally:
        path.unlink(missing_ok=True)
