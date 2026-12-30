import json
from zipfile import ZipFile

import pytest

from app.core.errors import Problem
from app.modules.transfer.archive import pack, unpack, verify
from app.supervisor.backup import backup
from app.supervisor.inventory import inventory, read_package


def test_package_limits(tmp_path):
    path = tmp_path / "copy.zip"
    files = {"database.json": b"{}", "database.sql": b""}
    files.update({f"assets/{i}/original": b"x" for i in range(9997)})
    pack(path, files, {"format": "boundary"})
    verify(unpack(path), "boundary")
    original = path.read_bytes()
    with pytest.raises(Problem):
        pack(path, {**files, "one_more": b""}, {"format": "boundary"})
    with pytest.raises(Problem):
        pack(path, {"../bad": b""}, {"format": "boundary"})
    assert path.read_bytes() == original
    with pytest.raises(Problem):
        unpack(path, max_bytes=1)
    with ZipFile(tmp_path / "bad.zip", "w", compression=8) as z:
        z.writestr("huge", b"0" * 102400)
    with pytest.raises(Problem):
        unpack(tmp_path / "bad.zip")


def test_unpack_counts_single_and_multiple_chunks_against_the_same_limit(tmp_path):
    path = tmp_path / "mixed.zip"
    block = bytes(range(256)) * 4096
    files = {"empty": b"", "exact": block, "split": block + b"!"}
    with ZipFile(path, "w") as archive:
        for name, contents in files.items():
            archive.writestr(name, contents)
    total = sum(map(len, files.values()))
    assert unpack(path, max_bytes=total) == files
    with pytest.raises(Problem, match="解压总大小超限"):
        unpack(path, max_bytes=total - 1, fingerprint=lambda name: name == "split")
    with pytest.raises(Problem, match="解压总大小超限") as failed:
        unpack(path, max_bytes=total - 1)
    assert (failed.value.code, failed.value.status) == ("INVALID_ARCHIVE", 422)


def test_preview_checks_every_byte_without_retaining_originals(client, db, tmp_path):
    from api_client import post
    from asset_commands import upload
    from app.modules.transfer.archive import sha
    from app.platform.files import FileFingerprint

    source = tmp_path / "library.zip"
    note = post(client, "/notes", title="校验").json()["data"]
    originals = {}
    for content in (b"small", bytes(range(256)) * 4096 + b"!"):
        aid = upload(client, note["id"], content)
        originals[f"assets/{aid}/original"] = content
    backup(db, source)
    full = read_package(source)
    preview = read_package(source, retain_files=False)
    assert full[:2] == preview[:2]
    assert full[2] == originals
    assert preview[2] == {name: FileFingerprint(len(data), sha(data)) for name, data in originals.items()}
    assert inventory(*full[1:]) == inventory(*preview[1:])

    members = unpack(source)
    # Keep file sizes and ZIP CRCs valid. Only the manifest can detect these changes.
    for key in [*originals, "database.sql"]:
        invalid = tmp_path / "invalid.zip"
        with ZipFile(invalid, "w") as z:
            for name, data in members.items():
                if name == key:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                z.writestr(name, data)
        for retain in (False, True):
            with pytest.raises(Problem, match="文件完整性校验失败") as failed:
                read_package(invalid, retain_files=retain)
            assert (failed.value.code, failed.value.status) == ("INVALID_ARCHIVE", 422)


def test_roundtrip(db, tmp_path):
    package = backup(db, tmp_path / "backup.zip")
    _, tables, files = read_package(package)
    summary = inventory(tables, files)
    assert summary["libraries"] and "business_events" in summary
    assert not tables["operation_receipts"]
    assert all(r["lease_token"] is None for r in tables["jobs"])
    assert all(r["secret_ref"] is None for r in tables["provider_configs"])
    tables.pop("business_events")
    malicious = {**files, "database.json": json.dumps(tables).encode(), "database.sql": b"ignored"}
    manifest = verify(unpack(package), "gulunote-backup")
    manifest["counts"].pop("business_events")
    pack(tmp_path / "bad.zip", malicious, manifest)
    with pytest.raises(Problem):
        read_package(tmp_path / "bad.zip")


def test_backup_redaction_is_independent_of_source_rows():
    from copy import deepcopy
    from app.supervisor.inventory import strip_authority

    private = {
        "id": "retained", "items": [{"title": "kept", "review_token": "private"}],
        "frozen": {"text": "private"}, "feature_version": "private", "secret_ref": "private",
        "api_key": "private", "provider_credential": "private", "authorization": "private",
        "nested": [{"service_secret": "private", "key": 0, "execution_grant": "private"}],
    }
    original = {
        "jobs": [dict(payload_json=private, result_json=[private], lease_token="private", lease_until=1)],
        "provider_configs": [{"secret_ref": "private"}],
        "app_settings": [{"key": "rule_scope_a"}, {"key": "safe"}],
        "transfer_requests": [
            {"kind": "import", "payload_json": {"token": "private", "encoding": "utf8"}},
            {"kind": "export", "payload_json": {"title": "x"}},
        ],
        "uploads": [{"receive_token": "private"}],
        "operation_receipts": [private], "note_batches": [private], "note_batch_items": [private],
        "deletion_previews": [private], "notes": [{"markdown": "untouched"}],
    }
    before = deepcopy(original)
    exported = original.copy()
    strip_authority(exported)
    assert original == before
    public = {"id": "retained", "items": [{"title": "kept"}], "nested": [{"key": 0}]}
    assert exported == {
        "jobs": [dict(payload_json=public, result_json=[public], lease_token=None, lease_until=None)],
        "provider_configs": [{"secret_ref": None}],
        "app_settings": [{"key": "safe"}],
        "transfer_requests": [
            {"kind": "import", "payload_json": {"encoding": "utf8"}},
            {"kind": "export", "payload_json": {"title": "x"}},
        ],
        "uploads": [{"receive_token": None}], "notes": before["notes"],
        "operation_receipts": [], "deletion_previews": [], "note_batches": [], "note_batch_items": [],
    }


def test_quarantine_prepares_a_separate_epoch_without_copying_note_history():
    from copy import deepcopy
    from app.supervisor.candidate import quarantine
    from app.supervisor.inventory import HEAD, convert

    source = {
        "libraries": [{"id": "source", "epoch": "old"}],
        "library_history_epochs": [{"epoch": "previous"}],
        "library_heads": [{"authorization_version": 4, "last_change_seq": 5}],
        "changes": [{"seq": 5}], "client_note_cursors": [{"seq": 3}],
        "provider_configs": [{"secret_ref": "private"}],
        "jobs": [{"state": "pending", "payload_json": {"token": "private"}, "result_json": {}}],
        "ai_requests": [{"state": "queued"}],
        "ai_automation_rules": [{"enabled": True, "revision": 3}],
        "app_settings": [{"key": "trash_retention_days", "value_json": 14, "revision": 2}],
        "uploads": [{"state": "receiving", "receive_token": "private"}],
        "transfer_requests": [{"kind": "export", "state": "ready", "result_key": "result"}],
        "asset_refs": [{"ref_kind": "export"}],
        "assets": [{"state": "ready", "thumbnail_status": "ready"}],
        "notes": [{"markdown": "正文"}], "note_versions": [{"markdown": "上一版"}],
        "business_events": [{"delta": {"title": ["旧名", "新名"]}}],
    }
    before = deepcopy(source)
    new = quarantine(convert(HEAD, source), "new")
    assert source == before
    assert new["libraries"][0]["epoch"] == "new"
    assert new["library_heads"][0]["authorization_version"] == 5
    assert new["library_history_epochs"][-1] == {"library_id": "source", "epoch": "old"}
    assert not new["changes"] and not new["client_note_cursors"]
    assert new["jobs"][0]["payload_json"] == {}
    assert new["jobs"][0]["state"] == new["ai_requests"][0]["state"] == "needs_confirmation"
    assert not new["ai_automation_rules"][0]["enabled"]
    assert new["app_settings"][0]["value_json"] == 0
    assert new["uploads"][0]["state"] == "cancelled"
    assert new["transfer_requests"][0]["result_key"] is None
    assert new["assets"][0]["thumbnail_status"] == "pending" and not new["asset_refs"]
    for name in ("notes", "note_versions", "business_events"):
        assert new[name] is source[name]


def test_invalid_backup_preserves_previous_file_and_source(client, db, tmp_path):
    from api_client import data, post
    from asset_commands import upload
    from app.supervisor.cutover import current
    from app.supervisor.maintenance import publish_backup

    note = data(post(client, "/notes", title="资料", markdown="保留原件"))
    aid = upload(client, note["id"], b"original")
    package = backup(db, tmp_path / "saved.zip")
    previous = package.read_bytes()
    snapshot = current(db)
    snapshot[1]["notes"][0]["content_hash"] = "f" * 64
    before = inventory(*snapshot[1:])
    with pytest.raises(Problem, match="Note location or digest mismatch"):
        publish_backup(snapshot, package)
    assert inventory(*snapshot[1:]) == before
    assert package.read_bytes() == previous
    assert read_package(package)[2]["assets/" + aid + "/original"] == b"original"
    assert not list(tmp_path.glob("saved.zip.*.tmp"))


def test_backup_preserves_typed_text_in_both_exports(db, tmp_path):
    from app.supervisor.backup import publish_backup
    from app.supervisor.cutover import current

    snapshot = current(db)
    tables = snapshot[1]
    library = tables["libraries"][0]["id"]
    value = {"标题": "🌙'组合字e\u0301\r\n", "items": [True, None, 1.5]}
    setting = dict(library_id=library, key="example", value_json=value, revision=4)
    tables["app_settings"].append(setting)

    package = tmp_path / "backup.zip"
    publish_backup(snapshot, package)
    members = unpack(package)
    assert setting in read_package(package)[1]["app_settings"]
    encoded = json.dumps(value, ensure_ascii=False).encode().hex()
    expected = (
        "INSERT INTO `app_settings` (`library_id`,`key`,`value_json`,`revision`) VALUES ("
        f"CONVERT(X'{library.encode().hex()}' USING utf8mb4),"
        f"CONVERT(X'{b'example'.hex()}' USING utf8mb4),CONVERT(X'{encoded}' USING utf8mb4),4);"
    )
    assert expected.encode() in members["database.sql"].splitlines()
