"""在独立副本上核对回退确认和后续写入。"""

import pytest
from fastapi.testclient import TestClient

from app.core.errors import Problem
from app.core.types import uid
from app.desktop.roles import migrate
from app.infrastructure.db import Database
from app.supervisor.cutover import preview, prepare, release, confirm_rollback, read, current
from app.supervisor.inventory import read_package
from app.main import create_app


def test_stale_rollback_preserves_both_writes(offline_copy):
    with offline_copy(pairs=3) as (db, schemas, _):
        exercise_stale(db, schemas)


def exercise_stale(db, schemas):
    report = preview(db, "upgrade")
    action = prepare(db, report, report["confirmation"], candidate=schemas[0], trial=schemas[1])
    active = Database(db.config)
    release(active, action["id"])
    backups = db.config.root / "backups"
    source = backups / action["id"] / "before.zip"

    def save(title):
        with TestClient(create_app(db.config, management=True)) as client:
            boot = client.get("/api/v1/bootstrap").json()["data"]
            return client.post(
                "/api/v1/notes",
                headers={"x-csrf-token": boot["csrf_token"]},
                json={"title": title, "library_epoch": boot["library_epoch"], "operation_id": uid()},
            ).json()["data"]["id"]

    def preserve(i):
        report = preview(active, "rollback", source)
        return prepare(active, report, report["confirmation"], candidate=schemas[i],
                       trial=schemas[i+1], source=source)

    a = save("甲")
    stale = preserve(2)
    directory = backups / stale["id"]
    original = (directory / "before.zip").read_bytes()
    b = save("乙")
    before = current(active)
    with pytest.raises(Problem, match="Source changed") as rejected:
        confirm_rollback(active, stale["id"], stale["preservation_confirmation"])
    assert rejected.value.status == 422
    assert current(active) == before and active.gate.read_active() == action["new"]
    print("old confirmation 422, pointer and current snapshot unchanged")
    assert not active.gate.intent.exists()
    # 模拟作废已持久化、维护意图尚未清除时断电。放写证据不明必须继续维护。
    from app.infrastructure.runtime_gate import atomic_json
    from app.platform import locks
    from app.supervisor.backup import recover_maintenance

    released = read(active.gate.journal)
    atomic_json(active.gate.intent, {"operation": "cutover", "id": stale["id"], "old": action["new"]})
    atomic_json(active.gate.journal, {**released, "phase": "verified"})
    with open(db.config.root / "runtime/instance.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX)
        with pytest.raises(Problem, match="Cannot prove"):
            recover_maintenance(db.config)
    assert active.gate.intent.exists() and active.gate.read_active() == action["new"]
    atomic_json(active.gate.journal, released)
    print("unknown release held maintenance")
    for _ in range(2):
        migrate(cfg=active.config)
        preview(active, "rollback", source)
    assert read(directory / "journal.json")["phase"] == "invalidated"
    assert (directory / "before.zip").read_bytes() == original
    with pytest.raises(Problem):
        confirm_rollback(active, stale["id"], stale["preservation_confirmation"])
    assert not active.gate.intent.exists()
    fresh = preserve(4)
    assert fresh["phase"] == "preserved" and current(active) == before
    saved = read_package(backups / fresh["id"] / "before.zip")
    assert {a, b} <= {r["id"] for r in saved[1]["notes"]}
    with pytest.raises(Problem):
        confirm_rollback(active, fresh["id"], stale["preservation_confirmation"])
    assert active.gate.read_active() == action["new"]
    new = confirm_rollback(active, fresh["id"], fresh["preservation_confirmation"])
    assert new["phase"] == "verified" and active.gate.read_active() == new["new"]
    active.engine.dispose()
    print("two starts, new preview, both increments preserved, trial and fresh confirmation OK")
