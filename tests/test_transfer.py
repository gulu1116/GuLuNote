import zipfile
import pytest
from sqlalchemy import select
from app.core.errors import Problem
from app.infrastructure.db import Database
from app.modules.notes.schema import notes
from app.modules.transfer.archive import unpack, verify
from app.supervisor.backup import backup, restore
from app.worker.main import run_once
from test_notes import post


def test_archive_paths(tmp_path):
    p = tmp_path / "bad.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("../escape", "bad")
    with pytest.raises(Problem):
        unpack(p)


def test_export_and_backup_restore(client, db, tmp_path):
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
        result = restore(db, target, True)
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
