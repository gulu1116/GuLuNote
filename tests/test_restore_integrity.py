"""Restore must reject inconsistent relationships before changing the active library."""

import json
import pytest
from app.core.types import uid
from api_client import post
from asset_commands import upload


@pytest.mark.parametrize(
    "damage", ["history", "tag", "asset_ref", "task", "counts", "original", "duplicate", "encoding"]
)
def test_restore_rejects_broken_relationships_before_changing_library(client, db, tmp_path, damage):
    from app.supervisor import backup
    from app.supervisor.cutover import current, preview
    from app.modules.transfer.archive import unpack, pack
    from app.core.errors import Problem

    nid = post(client, "/notes", title="关系验收", markdown="当前正文").json()["data"]["id"]
    aid = upload(client, nid)
    row = client.get(f"/api/v1/notes/{nid}").json()["data"]
    response = client.put(
        f"/api/v1/notes/{nid}/content",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "writer_id": uid(),
            "client_seq": "1",
            "base_revision": row["revision"],
            "library_id": row["library_id"],
            "edit_token": row["edit_token"],
            "base_content_hash": row["content_hash"],
            "save_kind": "manual",
            "title": "关系验收",
            "markdown": f"[附件](asset:{aid})",
        },
    )
    assert response.status_code == 200
    post(client, "/tasks", title="关联事项", note_ids=[nid])
    target = tmp_path / "backup.zip"
    backup.backup(db, target)
    assert preview(db, "restore", target)["mode"] == "restore"
    files = unpack(target)
    manifest = json.loads(files.pop("manifest.json"))
    tables = json.loads(files["database.json"])
    if damage == "history":
        tables["note_versions"][0]["markdown"] = "正文被改动但摘要校验未更新"
    elif damage == "tag":
        tables["note_tags"].append(
            {"note_id": nid, "tag_id": uid(), "library_id": tables["libraries"][0]["id"]}
        )
        manifest["counts"]["note_tags"] = 1
    elif damage == "asset_ref":
        assert any(r["ref_kind"] == "version" for r in tables["asset_refs"])
        tables["asset_refs"] = [r for r in tables["asset_refs"] if r["ref_kind"] != "version"]
        manifest["counts"]["asset_refs"] = len(tables["asset_refs"])
    elif damage == "original":
        files[f"assets/{aid}/original"] = b"lost"  # Same length, with a matching ZIP manifest.
    elif damage == "duplicate":
        tables["notes"].append(tables["notes"][0])
        manifest["counts"]["notes"] += 1
    elif damage == "encoding":
        tables["app_settings"].append(
            dict(library_id=row["library_id"], key="example", value_json=["\ud800"], revision=1)
        )
        manifest["counts"]["app_settings"] += 1
    elif damage == "task":
        tables["task_note_links"][0]["task_id"] = uid()
    else:
        manifest["counts"] = {}
    files["database.json"] = json.dumps(tables).encode()
    pack(target, files, manifest)
    before = current(db)
    with pytest.raises(Problem) as failure:
        preview(db, "restore", target)
    assert current(db) == before
    assert (failure.value.code, failure.value.status) == ("INVALID_BACKUP", 422)
    expected = {
        "original": "Original file mismatch",
        "duplicate": "Duplicate primary key: notes",
        "encoding": "Invalid typed snapshot",
    }
    if damage in expected:
        assert failure.value.message == expected[damage]
    assert not db.gate.intent.exists() and not db.gate.active.exists()
    assert client.get(f"/api/v1/notes/{nid}").status_code == 200
    assert client.get(f"/api/v1/assets/{aid}/download").content == b"data"


def test_streamed_originals_match_the_full_snapshot_and_detect_late_changes(client, db, monkeypatch):
    from pathlib import Path
    from app.core.errors import Problem
    from app.supervisor import cutover
    from app.supervisor.inventory import capture, inventory, readback

    nid = post(client, "/notes").json()["data"]["id"]
    content = bytes(range(256)) * 1024 + b"tail"
    aid = upload(client, nid, content)
    path = db.asset_root / aid / "original"
    preview_id = uid()
    monkeypatch.setattr(cutover, "uid", lambda: preview_id)
    raw = cutover.current(db)
    full = cutover.describe(db, raw, "upgrade", None, preview_id)
    with db.snapshot() as conn:
        _, tables, files = capture(conn, db.asset_root)
        expected = inventory(tables, files)
        assert files[f"assets/{aid}/original"] == content
        read = Path.read_bytes

        def bounded(source):
            assert source != path
            return read(source)

        monkeypatch.setattr(Path, "read_bytes", bounded)
        preview = cutover.preview(db, "upgrade")
        assert preview.pop("required_bytes") == 8 * (
            len(json.dumps(tables, ensure_ascii=False).encode()) + len(content)
        )
        assert preview.pop("free_bytes") >= 0
        assert preview == full
        assert readback(conn, db.asset_root) == expected
        try:
            for broken in (content[:-1], content[:-1] + b"x", content + b"x"):
                path.write_bytes(broken)
                with pytest.raises(Problem, match="Original file mismatch") as error:
                    readback(conn, db.asset_root)
                assert (error.value.code, error.value.status) == ("INVALID_BACKUP", 422)
                with pytest.raises(Problem, match="Original file mismatch"):
                    cutover.preview(db, "upgrade")
        finally:
            path.write_bytes(content)
        assert readback(conn, db.asset_root) == expected
