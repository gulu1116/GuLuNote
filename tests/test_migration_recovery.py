"""Exercise the real Compose migration entry point after offline failures."""

from app.platform import locks
import os
import subprocess
import sys

import pytest
from sqlalchemy import select

from app.core.types import uid
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.modules.notes.schema import notes
from app.supervisor import backup as maintenance, cutover


def migrate(db):
    return subprocess.run(
        [sys.executable, "scripts/migrate.py"],
        env={
            **os.environ,
            "GULUNOTE_DB_URL": db.config.db_url,
            "GULUNOTE_DATA_ROOT": str(db.config.root),
        },
        capture_output=True,
        text=True,
        timeout=45,
    )


@pytest.mark.parametrize("phase", ["switching", "switched", "released"])
def test_migration_recovers_interrupted_restore(restore_copy, client, db, tmp_path, monkeypatch, phase):
    response = client.post(
        "/api/v1/notes",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "title": "恢复验收",
            "markdown": "恢复前后保留这段正文",
        },
    )
    assert response.status_code == 200
    nid = response.json()["data"]["id"]
    archive = tmp_path / "before.zip"
    maintenance.backup(db, archive)

    def interrupt(path, value):
        atomic_json(path, value)
        if (path.name == "restore-journal.json" and value.get("phase") == phase) or (
            phase == "switched" and path == db.gate.active
        ):
            raise SystemExit("simulated offline process interruption")

    monkeypatch.setattr(cutover, "atomic_json", interrupt)
    with pytest.raises(SystemExit):
        restore_copy(archive)
    assert db.gate.intent.exists()
    result = migrate(db)
    if phase == "switched":
        # Activation survived, but writes remain blocked until explicit release.
        assert result.returncode != 0
        record = cutover.read(db.gate.journal)
        assert record["phase"] == "verified"
        active = Database(db.config)
        try:
            cutover.release(active, record["id"])
        finally:
            active.engine.dispose()
        result = migrate(db)
    assert result.returncode == 0, result.stderr
    assert not db.gate.intent.exists()
    fresh = Database(db.config)
    try:
        with fresh.engine.connect() as connection:
            assert connection.scalar(select(notes.c.markdown).where(notes.c.id == nid)) == (
                "恢复前后保留这段正文"
            )
        journal = (db.config.root / "runtime/restore-journal.json").read_text()
        assert ('"aborted"' if phase == "switching" else '"released"') in journal
    finally:
        fresh.engine.dispose()
        db.gate.active.unlink(missing_ok=True)


@pytest.mark.parametrize("operation", ["upgrade", "backup"])
def test_offline_identity_on_a_pre_actions_library(client, db, tmp_path, operation):
    from dataclasses import replace

    from acceptance_environment import create_schema
    from app.core.errors import Problem
    from app.supervisor.candidate import isolated, load
    from app.supervisor.inventory import HEAD, OLD, capture, columns, read_package

    response = client.post("/api/v1/notes", json={
        "operation_id": uid(), "library_epoch": client.epoch, "title": "旧版记录", "markdown": "原始内容",
    })
    assert response.status_code == 200
    with db.engine.begin() as conn:
        _, tables, files = capture(conn, db.asset_root)
        schema = create_schema(conn)
    root = tmp_path / "test" / "old"
    try:
        rows = {name: [{c.name: row[c.name] for c in fields} for row in tables[name]]
                for name, fields in columns(OLD).items()}
        with isolated(db, schema) as engine:
            load(engine, (OLD, rows, files), root / "attachments", root / "checks")
            url = engine.url.render_as_string(hide_password=False)
        old = Database(replace(db.config, db_url=url, root=root))
        try:
            if operation == "upgrade":
                report = cutover.preview(old, "upgrade")
                assert (report["schema"], report["target_revision"]) == (OLD, HEAD)
            else:
                package = maintenance.backup(old, root / "backups" / "before.zip")
                revision, data, _ = read_package(package)
                assert revision == OLD and data["notes"] == rows["notes"]
            assert not old.gate.read_active()
            with old.engine.connect() as conn:
                assert capture(conn, old.asset_root) == (OLD, rows, files)
            old.gate.original["epoch" if operation == "upgrade" else "library_id"] = uid()
            atomic_json(old.gate.active, old.gate.original)
            blocked = root / "backups" / "blocked.zip"
            with pytest.raises(Problem, match="Active library identity changed") as error:
                if operation == "upgrade":
                    cutover.preview(old, "upgrade")
                else:
                    maintenance.backup(old, blocked)
            assert error.value.status == 423 and not blocked.exists()
        finally:
            old.engine.dispose()
    finally:
        with db.engine.begin() as conn:
            conn.exec_driver_sql(f"DROP DATABASE `{schema}`")


def test_migration_refuses_to_run_while_application_owns_directory(db):
    with open(db.config.root / "runtime/instance.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        result = migrate(db)
        assert result.returncode != 0
        assert "请先停止应用" in result.stderr
