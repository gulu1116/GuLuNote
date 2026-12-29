from copy import deepcopy

import pytest
from app.core.errors import Problem
from app.core.types import uid, digest
from sqlalchemy import inspect

from app.infrastructure.schema import metadata
from app.supervisor.backup_compat import upgrade_snapshot
from app.supervisor.inventory import HEAD, OLD


def test_registered_schema(db):
    schema = inspect(db.engine)
    assert set(schema.get_table_names()) == set(metadata.tables) | {"alembic_version"}
    for name, table in metadata.tables.items():
        assert set(table.c.keys()) == {column["name"] for column in schema.get_columns(name)}


@pytest.mark.parametrize("revision", [OLD, HEAD])
def test_schema_verification_rechecks_base_tables_before_fields(offline_copy, revision):
    from sqlalchemy import event
    from app.supervisor.inventory import schema

    with offline_copy(revision) as (db, _, _), db.engine.begin() as conn:
        sql = []
        conn.exec_driver_sql("CREATE VIEW note_titles AS SELECT title FROM notes")
        event.listen(conn, "before_cursor_execute", lambda c, cur, q, *a: sql.append(q))
        assert schema(conn) == revision
        count = len(sql)
        conn.exec_driver_sql("ALTER TABLE libraries ADD unexpected INT")
        conn.exec_driver_sql("CREATE TABLE extra (n INT)")
        with pytest.raises(Problem, match="Unknown tables"):
            schema(conn)
        conn.exec_driver_sql("DROP TABLE extra")
        with pytest.raises(Problem, match="Column mismatch: libraries"):
            schema(conn)
        conn.exec_driver_sql("ALTER TABLE libraries DROP unexpected")
        assert schema(conn) == revision
        conn.exec_driver_sql("ALTER TABLE notes DROP markdown")
        with pytest.raises(Problem, match="Column mismatch: notes"):
            schema(conn)
        assert count <= 2


@pytest.mark.parametrize("mode", ["preview", "backup"])
def test_maintenance_verifies_the_captured_library_once(db, mode):
    from sqlalchemy import event
    from app.supervisor.backup import backup
    from app.supervisor.cutover import current

    calls = []
    event.listen(db.engine, "before_cursor_execute", lambda c, cur, q, *a: calls.append(q))
    if mode == "preview":
        current(db)
    else:
        backup(db, db.config.root / "backups" / "one-read.zip")
    assert len([s for s in calls if "FROM libraries" in s]) == 1


def test_legacy_heads_and_receipts():
    lid, epoch, operation = uid(), uid(), uid()
    head = dict(library_id=lid, last_change_seq=12, tree_revision=3, search_revision=4)
    receipt = dict(
        library_id=lid, epoch=epoch, operation_id=operation,
        request_hash=digest({"route": "POST /notes",
                             "payload": {"operation_id": operation, "library_epoch": epoch}}),
        http_status=200, response_json={"id": uid(), "revision": "1"},
    )
    rows = {"library_heads": [head], "operation_receipts": [receipt]}
    target = "0017_library_safety"
    source = {"counts": dict.fromkeys(rows, 1), "schema_revision": "0016_knowledge"}
    original = deepcopy((rows, source))
    data, manifest = upgrade_snapshot(rows, source, target)
    assert (rows, source) == original
    assert data["library_heads"] == [
        dict(head, write_seq=0, first_write_seq=None, authorization_version=1)
    ]
    assert data["operation_receipts"] == [dict(receipt, route=None, local_only=True)]
    assert data["business_events"] == data["library_history_epochs"] == []
    assert manifest["counts"]["business_events"] == 0
    assert upgrade_snapshot(data, manifest, target) == (data, manifest)

    for name, extra in (("library_heads", "write_seq"), ("operation_receipts", "local_only")):
        for defect in ("missing", "null", "count", "field", "extra", "collection", "null_field"):
            bad, meta = deepcopy(original)
            if defect == "missing":
                del bad[name], meta["counts"][name]
            elif defect == "null":
                bad[name][0] = None
            elif defect == "count":
                meta["counts"][name] += 1
            elif defect == "field":
                del bad[name][0]["library_id"]
            elif defect == "extra":
                bad[name][0][extra] = 0
            elif defect == "collection":
                bad[name] = {}
            else:
                bad[name][0]["library_id"] = None
            unchanged = deepcopy((bad, meta))
            with pytest.raises(Problem) as err:
                upgrade_snapshot(bad, meta, target)
            assert (err.value.code, err.value.status) == ("INVALID_BACKUP", 422)
            assert (bad, meta) == unchanged


def test_nested_legacy_receipt_copy():
    import json

    lid, epoch = uid(), uid()
    rows = {
        "library_heads": [
            dict(library_id=lid, last_change_seq=4, tree_revision=1, search_revision=2)
        ],
        "operation_receipts": [
            dict(
                library_id=lid,
                epoch=epoch,
                operation_id=uid(),
                request_hash=digest({"operation": i}),
                http_status=200,
                response_json={"fields": [{"value": i}]},
            )
            for i in range(3)
        ],
    }
    meta = {"schema_revision": "0016_knowledge", "counts": {k: len(v) for k, v in rows.items()}}
    original = json.dumps([rows, meta])
    converted, _ = upgrade_snapshot(rows, meta, "0017_library_safety")
    converted["operation_receipts"][-1]["response_json"]["fields"].clear()
    assert json.dumps([rows, meta]) == original
    last = rows["operation_receipts"][-1]["response_json"]
    for _ in range(520):
        last["fields"] = [last["fields"]]
    original = json.dumps([rows, meta])
    rows, meta = json.loads(original)
    with pytest.raises(Problem) as failure:
        upgrade_snapshot(rows, meta, "0017_library_safety")
    assert (failure.value.code, failure.value.status) == ("INVALID_BACKUP", 422)
    assert json.dumps([rows, meta]) == original


def test_offline_source_identity_before_action_defaults():
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from app.desktop.trial import SourceDatabase

    source = SourceDatabase.__new__(SourceDatabase)
    source.trial_program = SimpleNamespace(identity={"version": "0.4.1"})
    source.gate = SimpleNamespace(original={"library_id": "prior", "epoch": "original"})
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE libraries (id TEXT, epoch TEXT)")
        conn.exec_driver_sql("INSERT INTO libraries VALUES ('prior', 'original')")
        assert source.identity(conn)["id"] == "prior"
        source.gate.original["epoch"] = "changed"
        with pytest.raises(Problem):
            source.identity(conn)
