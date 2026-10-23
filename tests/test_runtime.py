from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import pytest
from sqlalchemy import select, update, func
from app.core.types import Empty, uid, now
from app.core.errors import Problem
from app.infrastructure.uow import transact
from app.infrastructure.schema import changes, jobs, heads
from app.worker.queue import enqueue, claim, publish


def test_atomic_replay_and_epoch(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]
    cmd = Empty(operation_id=uid(), library_epoch=epoch)

    def action(tx):
        tx.change("probe", uid(), 1)
        return {"ok": True}

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: transact(db, cmd, "probe", action), range(8)))
    assert sum(not r.replayed for r in results) == 1
    with db.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(changes)) == 1
        assert c.scalar(select(heads.c.last_change_seq)) == 1
    with pytest.raises(Problem, match="同一操作"):
        transact(db, cmd, "changed", action)
    cmd.library_epoch = uid()
    with pytest.raises(Problem, match="恢复或切换"):
        transact(db, cmd, "probe", action)


def test_rollback_and_fencing(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]

    def broken(tx):
        tx.change("probe", uid(), 1)
        raise ValueError("rollback")

    with pytest.raises(ValueError):
        transact(db, Empty(operation_id=uid(), library_epoch=epoch), "bad", broken)
    with db.engine.connect() as c:
        assert c.scalar(select(heads.c.last_change_seq)) == 0
    transact(
        db,
        Empty(operation_id=uid(), library_epoch=epoch),
        "job",
        lambda tx: {"id": enqueue(tx, "probe", {}, uid())},
    )
    old = claim(db)
    with db.engine.begin() as c:
        c.execute(
            update(jobs)
            .where(jobs.c.id == old["id"])
            .values(lease_until=now() - timedelta(seconds=1))
        )
    new = claim(db)
    with pytest.raises(Problem):
        publish(db, old, lambda tx: {})
    publish(db, new, lambda tx: {"done": True})


def test_security(client):
    assert client.get("/api/v1/health/ready").status_code == 200
    assert client.get("/api/v1/bootstrap", headers={"host": "attacker.invalid"}).status_code == 403
    assert (
        client.post(
            "/api/v1/jobs/" + uid() + "/cancel", json={}, headers={"origin": "https://evil.invalid"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/jobs/" + uid() + "/cancel", json={}, headers={"x-csrf-token": ""}
        ).status_code
        == 403
    )


def test_counter_bounds():
    from pydantic import TypeAdapter, ValidationError
    from app.core.types import Counter

    adapter = TypeAdapter(Counter)
    assert adapter.validate_python("18446744073709551615") == "18446744073709551615"
    for value in ["18446744073709551616", "-1", "01", 1]:
        with pytest.raises(ValidationError):
            adapter.validate_python(value)
