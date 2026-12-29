"""Read database state, exercise epoch changes and drain the isolated worker."""

from datetime import timedelta
from functools import partial

from sqlalchemy import select, update

from app.core.types import now, uid
from app.infrastructure.schema import jobs, metadata


def snapshot(db):
    with db.engine.connect() as conn:
        return {name: conn.execute(select(table).order_by(*table.primary_key)).all()
                for name, table in metadata.tables.items()}


def rotate(db):
    from copy import deepcopy
    from app.supervisor.candidate import apply_changes, quarantine
    from app.supervisor.inventory import capture

    with db.engine.begin() as conn:
        _, before, _ = capture(conn, db.asset_root)
        after = deepcopy(before)
        epoch = uid()
        quarantine(after, epoch)
        apply_changes(conn, before, after)
        return epoch


def release(db):
    with db.engine.begin() as conn:
        conn.execute(
            update(jobs)
            .where(jobs.c.type == "ai_auto_prepare", jobs.c.state == "pending")
            .values(run_after=now() - timedelta(seconds=1))
        )


def drain(db, *, limit=30, message="jobs did not converge"):
    from app.worker.main import run_once

    for _ in range(limit):
        if not run_once(db):
            return
    raise AssertionError(message)


drain_automation = partial(drain, limit=20, message="automatic processing did not converge")
drain_cleanup = partial(drain, limit=100, message="cleanup did not converge")
