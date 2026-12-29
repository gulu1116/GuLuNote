import zipfile
import pytest
from sqlalchemy import select
from app.core.errors import Problem
from app.infrastructure.db import Database
from app.modules.notes.schema import notes
from app.modules.transfer.archive import unpack, verify
from app.supervisor.backup import backup
from app.worker.main import run_once
from test_notes import post
from test_object_fields import command


def test_archive_paths(tmp_path):
    p = tmp_path / "bad.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("../escape", "bad")
    with pytest.raises(Problem):
        unpack(p)


def test_export_and_backup_restore(restore_copy, client, db, tmp_path):
    c = client
    n = post(c, "/notes", title="恢复验收", markdown="原样\r\n  保留").json()["data"]["id"]
    e = post(c, "/exports", kind="note_markdown", target_ids=[n]).json()["data"]
    assert run_once(db)
    content = c.get("/api/v1/transfers/" + e["transfer_id"] + "/download")
    assert content.status_code == 200
    p = tmp_path / "export.zip"
    p.write_bytes(content.content)
    m = verify(unpack(p), "gulunote-export")
    assert m["notes"][0]["source_id"] == n
    target = tmp_path / "backup.zip"
    backup(db, target)
    old = c.epoch
    try:
        result = restore_copy(target)
        assert result["epoch"] != old
        fresh = Database(db.config)
        with fresh.engine.connect() as conn:
            row = conn.execute(select(notes).where(notes.c.id == n)).mappings().one()
            assert row["markdown"] == "原样\r\n  保留"
        fresh.engine.dispose()
    finally:
        db.gate.active.unlink(missing_ok=True)


def test_portable_roundtrip(client, db, tmp_path):
    import base64

    c = client
    n = post(c, "/notes", title="导出回导", markdown="原始正文").json()["data"]["id"]
    e = post(c, "/exports", kind="note_markdown", target_ids=[n]).json()["data"]
    assert run_once(db)
    blob = c.get("/api/v1/transfers/" + e["transfer_id"] + "/download").content
    p = post(c, "/imports/prepare", archive_base64=base64.b64encode(blob).decode()).json()["data"]
    result = post(
        c, "/imports/" + p["transfer_id"] + "/commit", preview_token=p["preview_token"]
    ).json()["data"]
    assert len(result["imported"]) == 1 and result["imported"][0] != n
    assert c.get("/api/v1/notes/" + result["imported"][0]).json()["data"]["markdown"] == "原始正文"


def test_rewrite_preserves_literal_code():
    from app.modules.transfer.links import rewrite

    source = "[图](asset:abc)\r\n`[图](asset:abc)`\r\n\r\n```md\r\n[图](asset:abc)\r\n```\r\n"
    result = rewrite(source, {"asset:abc": "../assets/file.png"})
    assert result == source.replace("[图](asset:abc)", "[图](../assets/file.png)", 1)


def test_rewrite_distinguishes_backtick_runs_titles_and_empty_destinations():
    from app.modules.transfer.links import rewrite

    link = "[图](asset:a)"
    literal = "``前 " + link + " `\r\n" + link + " 后``"
    source = literal + " " + link + " [空]()\r\n\r\n![空]()\r\n[图2](<asset:a> '标题')\r\n"
    expected = literal + " [图](images/a.png) [空]()\r\n\r\n![空](zero)\r\n[图2](<images/a.png> '标题')\r\n"
    assert rewrite(source, {"asset:a": "images/a.png", "": "zero"}) == expected


def test_restore_rebuilds_thumbnail_cache_missing_on_a_new_machine(restore_copy, client, db, tmp_path):
    import io
    from PIL import Image
    from app.modules.assets.schema import assets

    nid = post(client, "/notes", title="跨系统图片恢复").json()["data"]["id"]
    output = io.BytesIO()
    Image.new("RGB", (80, 60), "#265b42").save(output, "PNG")
    content = output.getvalue()
    upload = post(client, "/uploads", note_id=nid, category="image", file_name="source.png",
                  declared_mime="image/png", expected_bytes=len(content)).json()["data"]["upload_id"]
    response = client.put(f"/api/v1/uploads/{upload}/body", content=content,
                          headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch})
    assert response.status_code == 200
    aid = post(client, f"/uploads/{upload}/complete").json()["data"]["asset_id"]
    assert run_once(db)
    thumbnail = db.config.root / "thumbnails" / f"{aid}.png"
    assert thumbnail.exists()
    archive = tmp_path / "portable-backup.zip"
    backup(db, archive)
    thumbnail.unlink()  # A fresh Windows/Linux target has no source-side cache.
    fresh = None
    try:
        restore_copy(archive)
        fresh = Database(db.config)
        with fresh.engine.connect() as connection:
            assert connection.scalar(select(assets.c.thumbnail_status).where(assets.c.id == aid)) == "pending"
        from app.worker.maintenance import collect
        collect(fresh)
        assert run_once(fresh)
        with fresh.engine.connect() as connection:
            assert connection.scalar(select(assets.c.thumbnail_status).where(assets.c.id == aid)) == "ready"
        assert thumbnail.read_bytes().startswith(b"\x89PNG")
    finally:
        if fresh:
            fresh.engine.dispose()
        db.gate.active.unlink(missing_ok=True)


def test_pdf_render_uses_the_export_snapshot(client):
    note = post(client, "/notes", title="导出前", markdown="保留这一版").json()["data"]
    job = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    path = "/api/v1/transfers/" + job["transfer_id"]
    assert client.get(path).json()["data"]["job_id"] == job["job_id"]
    assert client.patch("/api/v1/notes/" + note["id"] + "/metadata",
                        json=command(note, title="导出后")).is_success
    render = client.get(path + "/render").json()["data"]["notes"]
    assert len(render) == 1 and render[0]["id"] == note["id"] and render[0]["title"] == "导出前"


def test_transfer_read_guards_and_epoch(client, db):
    from sqlalchemy import update
    from app.core.types import uid
    from app.modules.transfer.schema import transfers
    from test_note_lifecycle import recycle

    def rejected(path, status, code):
        result = client.get(path)
        assert result.status_code == status and result.json()["error"]["code"] == code

    note = post(client, "/notes", markdown="导出资料").json()["data"]
    archive = post(client, "/exports", kind="note_markdown", target_ids=[note["id"]]).json()["data"]
    url = "/api/v1/transfers/" + archive["transfer_id"]
    rejected(url + "/render", 404, "NOT_FOUND")
    rejected(url + "/download", 409, "TRANSFER_NOT_READY")
    assert run_once(db)
    pdf = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    render = "/api/v1/transfers/" + pdf["transfer_id"] + "/render"
    assert recycle(client, "note", note["id"], note["revision"]).is_success
    rejected(render, 410, "NOTE_DELETED")
    rejected(url + "/download", 410, "NOTE_DELETED")
    assert client.get(url).json()["data"] == {
        "id": archive["transfer_id"], "job_id": archive["job_id"],
        "kind": "note_markdown", "state": "succeeded",
    }
    with db.engine.begin() as conn:
        conn.execute(update(transfers).values(epoch=uid()))
    rejected(url, 404, "NOT_FOUND")
    rejected(render, 404, "NOT_FOUND")
    rejected(url + "/download", 409, "TRANSFER_NOT_READY")


def test_pdf_worker_checks_original_before_rendering(client, db, monkeypatch):
    from app.modules.transfer import service
    from app.worker.queue import claim
    from test_review_regressions import upload

    note = post(client, "/notes", markdown="渲染前核对原件").json()["data"]
    aid = upload(client, note["id"])
    job = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    (db.asset_root / aid / "original").write_bytes(b"oops")
    monkeypatch.setattr(service, "render_pdf", lambda *args: pytest.fail("corrupt original"))
    with pytest.raises(Problem) as exc:
        service.export(db, claim(db))
    assert (exc.value.status, exc.value.code) == (422, "FILE_CORRUPT")
    assert client.get("/api/v1/transfers/" + job["transfer_id"] + "/download").status_code == 409
