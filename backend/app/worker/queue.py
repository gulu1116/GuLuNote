from datetime import timedelta
from sqlalchemy import select, update
from app.core.errors import Problem
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.modules import features
from app.infrastructure.uow import internal, locked_tx

from .jobs import enqueue, enqueue_many, fenced, publish

__all__ = ["TERMINAL", "claim", "renew", "fail", "enqueue", "enqueue_many", "fenced", "publish"]
TERMINAL = {"succeeded", "failed", "cancelled", "needs_confirmation"}


def failure_state(job):
    if job["type"].startswith("ai_"):
        return "needs_confirmation"
    return "failed" if job["attempt"] >= job["max_attempts"] else "retry_wait"


def claim(db):
    with db.gate.shared(), db.engine.begin() as c:
        tx = locked_tx(db, c)
        # Expired AI requests are not silently re-dispatched.
        expired = (
            c.execute(
                select(jobs.c.id, jobs.c.type, jobs.c.attempt, jobs.c.max_attempts)
                .where(
                    jobs.c.library_id == tx.lid,
                    jobs.c.epoch == tx.epoch,
                    jobs.c.state == "running",
                    jobs.c.lease_until < now(),
                )
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .all()
        )
        for j in expired:
            c.execute(
                update(jobs)
                .where(jobs.c.id == j["id"])
                .values(
                    state=failure_state(j), lease_token=None, last_error="LEASE_EXPIRED", run_after=now()
                )
            )
        j = (
            c.execute(
                select(jobs)
                .where(
                    jobs.c.library_id == tx.lid,
                    jobs.c.epoch == tx.epoch,
                    jobs.c.state.in_(["pending", "retry_wait"]),
                    jobs.c.run_after <= now(),
                    jobs.c.cancel_requested.is_(False),
                )
                .order_by(jobs.c.run_after, jobs.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .first()
        )
        if not j:
            if expired:
                tx.flush_head()
            return None
        reason = None
        if j["type"] in ("ai_question", "ai_analysis"):
            from app.modules.ai.scope import recheck

            try:
                recheck(tx, j, db)  # Includes current feature authorization under this lock.
            except Problem as error:
                reason = error.code
        elif not features.authorized_job(tx, j):
            reason = "AUTHORIZATION_CHANGED"
        if reason:
            c.execute(update(jobs).where(jobs.c.id == j["id"]).values(
                state="needs_confirmation", last_error=reason
            ))
            tx.flush_head()
            return None
        lease = dict(
            state="running",
            attempt=j["attempt"] + 1,
            lease_token=uid(),
            lease_until=now() + timedelta(seconds=60),
            heartbeat_at=now(),
        )
        c.execute(update(jobs).where(jobs.c.id == j["id"]).values(**lease))
        tx.flush_head()
        return {**j, **lease}


def renew(db, job):
    with db.gate.shared(), db.engine.begin() as c:
        tx = locked_tx(db, c)
        if tx.epoch != job["epoch"]:
            return False
        changed = c.execute(
            update(jobs)
            .where(
                jobs.c.id == job["id"],
                jobs.c.library_id == tx.lid,
                jobs.c.epoch == job["epoch"],
                jobs.c.state == "running",
                jobs.c.lease_token == job["lease_token"],
                jobs.c.lease_until > now(),
                jobs.c.cancel_requested.is_(False),
            )
            .values(heartbeat_at=now(), lease_until=now() + timedelta(seconds=60))
        ).rowcount
        if changed:
            tx.flush_head()
    return bool(changed)


def fail(db, job, code):
    def command(tx):
        j = fenced(tx, job)
        state = failure_state(j)
        tx.conn.execute(
            update(jobs)
            .where(jobs.c.id == job["id"])
            .values(
                state=state,
                phase="error",
                last_error=code,
                lease_token=None,
                run_after=now() + timedelta(seconds=2 if j["attempt"] == 1 else 10),
            )
        )
        if j["type"] == "export" and state in TERMINAL:
            from app.modules.transfer.service import release_pins
            from app.modules.transfer.schema import transfers

            tid = j["payload_json"]["transfer_id"]
            release_pins(tx, tid)
            tx.conn.execute(update(transfers).where(transfers.c.id == tid).values(state="failed"))

    try:
        internal(db, job["epoch"], command)
    except Problem:
        pass
