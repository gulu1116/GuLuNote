from ai_commands import confirmed_post, enable
from sqlalchemy import select
from app.core.types import uid
from app.modules.notes.schema import notes
from app.modules.assets.schema import assets
from app.supervisor.backup_compat import upgrade_snapshot
from app.worker.main import run_once
from test_notes import post


def test_old_archive_client_is_rejected_and_note_remains_in_question_scope(client, db):
    note = post(client, "/notes", title="MySQL", markdown="连接池资料").json()["data"]
    assert (
        client.put(
            f"/api/v1/notes/{note['id']}/archive",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "1",
                "value": True,
            },
        ).status_code
        == 409
    )
    listed = client.get("/api/v1/notes").json()["data"]["items"]
    assert listed[0]["id"] == note["id"] and listed[0]["archived_at"] is None
    legacy = client.get("/api/v1/ai/organization/legacy-archive").json()["data"]
    assert note["id"] not in legacy["note_ids"]
    assert client.get("/api/v1/search?q=连接池").json()["data"]["items"]
    enable(client)
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    request = confirmed_post(client, "/ai/questions", question="连接池", scope={"kind":"all"}, provider_id=p["id"]).json()["data"]
    assert run_once(db)
    result = client.get(f"/api/v1/ai/requests/{request['request_id']}").json()["data"]
    assert result["evidence"][0]["note_id"] == note["id"] and not result["result_json"].get("no_evidence")
    request = confirmed_post(
        client,
        "/ai/questions",
        question="连接池",
        provider_id=p["id"],
        scope={"kind": "all", "include_archived": True},
    ).json()["data"]
    assert run_once(db)
    assert client.get(f"/api/v1/ai/requests/{request['request_id']}").json()["data"]["evidence"]


def recycle(client, kind, id, revision):
    token = post(client, "/recycle-previews", target_type=kind, target_id=id).json()["data"]
    return post(client, f"/{kind}s/{id}/trash", expected_revision=revision,
                preview_token=token["preview_token"])


def read_restore(client, kind, group_id, revision):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    groups = client.get("/api/v1/trash").json()["data"]["items"]
    item = next(g for g in groups if g["kind"] == kind and g["id"] == group_id)
    assert item["revision"] == revision
    assert item["library_id"] == boot["library_id"]
    assert item["library_epoch"] == boot["library_epoch"] == client.epoch
    return dict(library_id=item["library_id"], library_epoch=item["library_epoch"],
                authorization_version=boot["authorization_version"], expected_revision=revision)


def restore_group(client, kind, group_id, revision, **options):
    scope = read_restore(client, kind, group_id, revision)
    return post(client, f"/trash/{kind}/{group_id}/restore", **scope, **options)


def test_trash_preserves_content_and_restores_whole_folder(client, db):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="项目资料").json()["data"]
    note = post(client, "/notes", folder_id=folder["id"], title="原文", markdown="必须保留").json()[
        "data"
    ]
    assert recycle(client, "folder", folder["id"], "1").status_code == 200
    assert client.get(f"/api/v1/notes/{note['id']}").status_code == 410
    with db.engine.connect() as conn:
        assert conn.scalar(select(notes.c.markdown).where(notes.c.id == note["id"])) == "必须保留"
    trash = client.get("/api/v1/trash").json()["data"]["items"]
    assert len(trash) == 1 and trash[0]["kind"] == "folder"
    assert restore_group(client, "folder", folder["id"], trash[0]["revision"]).status_code == 200
    actual = client.get(f"/api/v1/notes/{note['id']}").json()["data"]
    assert actual["folder_id"] == folder["id"] and actual["markdown"] == "必须保留"
    assert not client.get("/api/v1/trash").json()["data"]["items"]


def test_trash_purge_requires_fresh_preview(client, db):
    note = post(client, "/notes", title="删除测试", markdown="原文").json()["data"]
    recycle(client, "note", note["id"], "1")
    preview = post(client, "/trash/previews", target_type="note", target_id=note["id"]).json()[
        "data"
    ]
    item = client.get("/api/v1/trash").json()["data"]["items"][0]
    assert restore_group(client, "note", note["id"], item["revision"]).status_code == 200
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 404
    current = client.get(f"/api/v1/notes/{note['id']}").json()["data"]
    recycle(client, "note", note["id"], current["revision"])
    preview = post(client, "/trash/previews", target_type="note", target_id=note["id"]).json()[
        "data"
    ]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    assert run_once(db)
    with db.engine.connect() as conn:
        assert not conn.scalar(select(notes.c.id).where(notes.c.id == note["id"]))
        assert not conn.scalar(select(assets.c.id).where(assets.c.owner_note_id == note["id"]))


def test_old_backup_upgrade_only_adds_known_nullable_fields():
    tables = {"notes": [{"id": "example"}], "folders": [{"id": "folder"}]}
    manifest = {"schema_revision": "6f8bae938482", "counts": {"notes": 1, "folders": 1}}
    upgraded, meta = upgrade_snapshot(tables, manifest, "0010_lifecycle")
    assert upgraded["notes"][0]["archived_at"] is None
    assert upgraded["folders"][0]["trash_group_id"] is None
    assert meta["migrated_from"] == "6f8bae938482"


def test_legacy_backup_restores_into_migrated_schema(restore_copy, client, db, tmp_path):
    import json
    from app.supervisor import backup
    from app.modules.transfer.archive import unpack, pack
    from app.infrastructure.db import Database

    note = post(client, "/notes", title="旧备份资料", markdown="保留原文").json()["data"]
    target = tmp_path / "legacy.zip"
    backup.backup(db, target)
    files = unpack(target)
    manifest = json.loads(files.pop("manifest.json"))
    tables = json.loads(files["database.json"])
    from app.supervisor.inventory import OLD, columns

    # Reconstruct the actual old table layout before removing lifecycle fields.
    tables = {
        key: [{col.name: row[col.name] for col in cols} for row in tables[key]]
        for key, cols in columns(OLD).items()
    }
    manifest["counts"] = {key: len(values) for key, values in tables.items()}
    for table, fields in [
        ("notes", ["archived_at", "trashed_at", "trash_group_id", "manual_folder"]),
        ("folders", ["trashed_at", "trash_group_id"]),
    ]:
        for row in tables[table]:
            for field in fields:
                row.pop(field)
    for name in [
        "ai_organization_batches",
        "ai_organization_operations",
        "ai_automation_rules",
        "ai_created_artifacts",
        "ai_session_metadata",
        "ai_asset_documents",
        "ai_organization_drafts",
        "ai_classification_preferences",
        "note_legacy_archives",
        "knowledge_collections",
        "knowledge_cards",
    ]:
        tables.pop(name, None)
        manifest["counts"].pop(name, None)
    for row in tables.get("ai_citations", []):
        for key in ["source_kind", "source_id", "metadata_json"]:
            row.pop(key, None)
    manifest["schema_revision"] = "6f8bae938482"
    files["database.json"] = json.dumps(tables).encode()
    pack(target, files, manifest)
    restore_copy(target)
    restored = Database(db.config)
    try:
        with restored.engine.connect() as conn:
            actual = conn.execute(select(notes).where(notes.c.id == note["id"])).mappings().one()
            assert actual["markdown"] == "保留原文" and actual["archived_at"] is None
    finally:
        restored.engine.dispose()
