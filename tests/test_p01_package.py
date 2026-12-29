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
    with pytest.raises(Problem, match="解压总大小超限") as failed:
        unpack(path, max_bytes=total - 1)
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


def check_authority(db, directory):
    """生成旧格式和新格式两份数据表示，核对真实导出及带原回执的外来包。"""
    from copy import deepcopy
    from app.core.types import uid, now
    from app.supervisor.cutover import current
    from app.supervisor.backup import publish_backup
    from app.supervisor.inventory import encode, OLD

    schema, tables, files = current(db)
    library = tables["libraries"][0]
    common = {"library_id": library["id"], "epoch": library["epoch"]}
    secret, lease, upload, transfer, token = [uid() for _ in range(5)]
    stamp = encode(now())
    owner = tables["notes"][0]["id"]
    asset = uid()
    tables["provider_configs"].append(
        dict(
            library_id=library["id"],
            id=uid(),
            display_name="sample",
            kind="openai_compatible_chat_completions",
            endpoint="",
            model="sample",
            revision=1,
            secret_ref=secret,
            parameters_json={},
        )
    )
    tables["jobs"].append(
        dict(
            common,
            id=uid(),
            type="thumbnail",
            payload_version=1,
            payload_json={},
            dedupe_key=uid(),
            state="running",
            phase="running",
            attempt=1,
            max_attempts=3,
            run_after=stamp,
            lease_token=lease,
            lease_until=stamp,
            heartbeat_at=stamp,
            cancel_requested=False,
            progress_current=0,
            progress_total=1,
            last_error=None,
            result_json=None,
            created_at=stamp,
        )
    )
    tables["uploads"].append(
        dict(
            common,
            id=uid(),
            note_id=owner,
            category="document",
            original_name="x",
            declared_mime="text/plain",
            expected_bytes=1,
            received_bytes=None,
            sha256=None,
            state="new",
            receive_token=upload,
            temp_key=None,
            reserved_asset_id=asset,
            final_key=asset + "/original",
        )
    )
    tables["transfer_requests"].append(
        dict(
            common,
            id=uid(),
            kind="import",
            state="preview",
            payload_json={"token": transfer},
            result_key=None,
            job_id=None,
            created_at=stamp,
        )
    )
    receipt = dict(
        common,
        operation_id=uid(),
        request_hash="c" * 64,
        http_status=200,
        response_json={"items": [{"edit_token": token, "preview_token": transfer}]},
    )
    if schema != OLD:
        receipt.update(route="POST /notes", local_only=False)
    tables["operation_receipts"].append(receipt)
    original = deepcopy(tables)
    path = directory / "redacted.zip"
    publish_backup((schema, tables, files), path)
    assert tables == original
    exported = unpack(path)
    for value in (secret, lease, upload, transfer, token):
        assert value.encode() not in exported["database.json"]
        assert value.encode().hex().encode() not in exported["database.sql"]
    manifest = verify(exported, "gulunote-backup")
    manifest["counts"] = {k: len(v) for k, v in tables.items()}
    pack(
        directory / "foreign.zip",
        {**files, "database.json": json.dumps(tables).encode(), "database.sql": b"not executed"},
        manifest,
    )
    _, restored, _ = read_package(directory / "foreign.zip")
    assert not restored["operation_receipts"]
    for value in (secret, lease, upload, transfer, token):
        assert value not in json.dumps(restored)
    print(schema, "credential fields, nested receipts, JSON, SQL, input unchanged OK")
