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


def test_migration_refuses_to_run_while_application_owns_directory(db):
    with open(db.config.root / "runtime/instance.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        result = migrate(db)
        assert result.returncode != 0
        assert "请先停止应用" in result.stderr
