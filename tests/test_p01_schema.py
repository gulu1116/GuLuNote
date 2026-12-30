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


def test_collection_membership_reuses_only_identical_filters_in_one_read(client, db):
    from datetime import timedelta
    from sqlalchemy import event, update
    from api_client import post
    from app.core.types import now
    from app.modules.notes.schema import notes
    from app.supervisor.candidate import collection_hits

    a, b = [post(client, "/notes", title=title).json()["data"] for title in ("A", "B")]
    lid, at = a["library_id"], now()

    def entry(**filters):
        return dict(id=uid(), library_id=lid, filters_json=filters)

    recent, repeated, all_notes, foreign = rows = [
        entry(days=1, pending_task=False), entry(pending_task=False, days=1), entry(), entry(),
    ]
    foreign["library_id"] = uid()
    data = {"knowledge_collections": rows}
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == a["id"]).values(updated_at=at - timedelta(days=1)))
        sql = []
        event.listen(conn, "before_cursor_execute", lambda c, cur, q, *args: sql.append(q))
        first = collection_hits(conn, data, at)
        assert len(sql) == 3
        assert list(first) == [r["id"] for r in rows]
        assert first[recent["id"]] == first[repeated["id"]] == [b["id"], a["id"]]
        assert first[foreign["id"]] == []
        later = collection_hits(conn, data, at + timedelta(microseconds=1))
        assert later[recent["id"]] == [b["id"]]
        assert later[all_notes["id"]] == [b["id"], a["id"]]
        conn.execute(update(notes).where(notes.c.id == b["id"]).values(state="trashed"))
        assert collection_hits(conn, data, at)[repeated["id"]] == [a["id"]]
        assert first[repeated["id"]] == [b["id"], a["id"]]
        rows.append(entry(folder_id=uid()))
        with pytest.raises(Problem, match="目录不存在"):
            collection_hits(conn, data, at)


def test_snapshot_rows_preserve_order_types_and_release_unfinished_reads(db, monkeypatch):
    from sqlalchemy import select
    from app.core.types import now
    from app.infrastructure.schema import changes
    from app.supervisor import inventory

    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        stamp, item = now(), uid()
        records = [dict(library_id=lid, entity_id=item, entity_type="note", action="create",
                        seq=i, revision=1, created_at=stamp) for i in range(1, 514)]
        conn.execute(changes.insert(), records)
        ordered = select(changes).order_by(changes.c.seq)
        expected = [dict(r, created_at=inventory.encode(stamp)) for r in records]
        actual = inventory.snapshot_rows(conn, ordered)
        assert actual == expected
        assert list(actual[0]) == list(changes.c.keys())
        original = inventory.encode

        def fail(value):
            if value == 130:
                raise ValueError("stop mid-table")
            return original(value)

        with monkeypatch.context() as patch:
            patch.setattr(inventory, "encode", fail)
            with pytest.raises(ValueError, match="stop mid-table"):
                inventory.snapshot_rows(conn, ordered)
        assert inventory.snapshot_rows(conn, ordered.offset(500)) == expected[500:]


def test_candidate_changes_only_touch_supplied_keys_in_bounded_batches(db):
    from sqlalchemy import event, select
    from app.core.types import now
    from app.infrastructure.schema import changes, receipts
    from app.supervisor.candidate import apply_changes
    from app.supervisor.inventory import encode

    with db.engine.begin() as conn:
        lib = db.identity(conn)
        lid, item, stamp = lib["id"], uid(), now()
        rows = [
            dict(library_id=lid, entity_id=item, entity_type="note", action="create",
                 seq=i, revision=1, created_at=stamp)
            for i in range(1, 1006)
        ]
        conn.execute(changes.insert(), rows)
        keys = [dict(library_id=lid, epoch=lib["epoch"], operation_id=uid()) for _ in range(2)]
        conn.execute(receipts.insert(), [
            dict(**key, request_hash="1" * 64, http_status=200, response_json={}) for key in keys
        ])
        before = {
            "changes": [dict(r, created_at=encode(stamp)) for r in rows[:-1]],
            "operation_receipts": [dict(**k, response_json={}) for k in keys],
        }
        after = {
            "changes": [dict(r, revision=2) for r in before["changes"][502:]],
            "operation_receipts": [dict(**k, response_json={"x": x}) for x, k in zip((True, 1), keys)],
        }
        after["changes"].extend(dict(before["changes"][0], seq=i) for i in (1006, 1007))
        original = digest([before, after])
        calls = []
        event.listen(conn, "before_cursor_execute", lambda *args: calls.append(args[2]))
        save = conn.begin_nested()
        calls.clear()
        apply_changes(conn, before, after)
        writes = len(calls)
        assert digest([before, after]) == original
        assert conn.execute(select(changes.c.seq, changes.c.revision).order_by(changes.c.seq)).all() == [
            *[(i, 2) for i in range(503, 1005)], (1005, 1), (1006, 1), (1007, 1)
        ]
        values = dict(conn.execute(select(receipts.c.operation_id, receipts.c.response_json)).all())
        assert values[keys[0]["operation_id"]]["x"] is True
        assert type(values[keys[1]["operation_id"]]["x"]) is int
        save.rollback()
        assert conn.execute(select(changes).order_by(changes.c.seq)).mappings().all() == rows
        assert all(v == {} for v in conn.scalars(select(receipts.c.response_json)))
        assert writes <= 7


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
