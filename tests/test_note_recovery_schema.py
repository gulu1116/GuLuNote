from copy import deepcopy

from sqlalchemy import inspect
from app.core.errors import Problem
from app.core.types import uid, now, content_hash
from app.infrastructure.schema import metadata
from app.supervisor.backup_compat import upgrade_snapshot
from app.supervisor.backup import backup
from app.modules.transfer.archive import unpack, verify
import json


def test_recovery_schema(db):
    target = "0018_note_recovery"
    schema = inspect(db.engine)
    assert set(schema.get_table_names()) == set(metadata.tables) | {"alembic_version"}
    for name, table in metadata.tables.items():
        assert set(table.c.keys()) == {column["name"] for column in schema.get_columns(name)}
    lid, op, note, vid = uid(), uid(), uid(), uid()
    version = dict(id=vid, library_id=lid, note_id=note, title="N", markdown="M",
                   created_at=now(), operation_id=op, content_hash=content_hash("N", "M"))
    for source in ("0016_knowledge", "0017_library_safety"):
        tables = {
            "library_heads": [dict(library_id=lid, last_change_seq=1, tree_revision=1, search_revision=1)],
            "note_versions": [version, dict(version, id=uid(), operation_id=uid())],
            "operation_receipts": [dict(library_id=lid, epoch=uid(), operation_id=op,
                                        request_hash="1"*64, http_status=200,
                                        response_json=dict(snapshot_created=True, note_id=note, snapshot_id=vid))],
        }
        if source == "0017_library_safety":
            tables["library_heads"][0].update(write_seq=2, first_write_seq=1, authorization_version=1)
            tables["operation_receipts"][0].update(route=None, local_only=True)
        manifest = dict(schema_revision=source, counts={k: len(v) for k, v in tables.items()})
        original = deepcopy((tables, manifest))
        new, result = upgrade_snapshot(tables, manifest, target)
        assert new["note_versions"][0] == dict(version, kind="manual")
        assert new["note_versions"][1]["kind"] == "protected"
        assert not new["note_batches"] and not new["note_batch_items"]
        assert result["schema_revision"] == target and (tables, manifest) == original
        tables["note_versions"][-1]["kind"] = "manual"
        invalid = deepcopy((tables, manifest))
        try:
            upgrade_snapshot(tables, manifest, target)
        except Problem as error:
            assert error.code == "INVALID_BACKUP" and (tables, manifest) == invalid
        else:
            raise AssertionError("accepted unexpected kind")
    archive = db.config.root / "backups" / "recovery.zip"
    backup(db, archive)
    files = unpack(archive)
    assert verify(files, "gulunote-backup")["schema_revision"] == "0023_workspace"
    rows = json.loads(files["database.json"])
    assert set(rows) == set(metadata.tables)
    assert all(v["kind"] in ("manual", "protected", "before_restore") for v in rows["note_versions"])


def test_draft_holders_accept_scoped_uuid_only_for_drafts():
    from uuid import UUID, uuid5
    import pytest
    from app.modules.assets.schema import refs
    from app.supervisor.inventory import decode

    holder = str(uuid5(UUID(uid()), "device-owner"))
    row = dict(asset_id=uid(), ref_owner_id=holder, ref_kind="draft")
    assert decode(refs, row) == row
    with pytest.raises(Problem):
        decode(refs, dict(row, ref_kind="current"))
    with pytest.raises(Problem):
        decode(refs, dict(row, asset_id=holder))
    for invalid in (holder.upper(), holder.replace("-", ""), "not-a-uuid"):
        with pytest.raises(Problem):
            decode(refs, dict(row, ref_owner_id=invalid))
