from datetime import timedelta
from sqlalchemy import case, select, update
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.modules import features
from app.infrastructure.uow import internal, locked_library

from .jobs import enqueue, enqueue_many, fenced, publish

__all__ = [
    "TERMINAL", "detail", "cancel", "claim", "renew", "fail",
    "enqueue", "enqueue_many", "fenced", "publish",
]
TERMINAL = {"succeeded", "failed", "cancelled", "needs_confirmation"}


def _job(conn, library, job_id, *columns):
    row = conn.execute(select(jobs.c.id, jobs.c.type, jobs.c.state, *columns).where(
        jobs.c.id == job_id, jobs.c.library_id == library["id"], jobs.c.epoch == library["epoch"],
    )).mappings().first()
    require(row, "NOT_FOUND", "任务不存在", 404)
    return row


def detail(conn, library, job_id):
    row = _job(conn, library, job_id, jobs.c.phase, jobs.c.attempt, jobs.c.last_error,
               jobs.c.result_json, jobs.c.progress_current, jobs.c.progress_total)
    return dict(
        id=row["id"], state=row["state"], phase=row["phase"], attempt=row["attempt"],
        last_error=row["last_error"], result_json=row["result_json"],
        current=str(row["progress_current"]), total=str(row["progress_total"]),
        can_cancel=row["type"] != "delete" and row["state"] not in TERMINAL,
    )


def _end_attempt(tx, job, state, **values):
    tx.conn.execute(update(jobs).where(jobs.c.id == job["id"]).values(state=state, **values))
    if job["type"] == "export" and state in TERMINAL:
        from app.modules.transfer.service import settle_exports

        settle_exports(tx, [(job["payload_json"]["transfer_id"], state)])


def cancel(tx, job_id):
    payload = case((jobs.c.type == "export", jobs.c.payload_json)).label("payload_json")
    row = _job(tx.conn, tx.library, job_id, payload)
    require(row["type"] != "delete", "CANCEL_NOT_ALLOWED", "已确认的删除只能继续清理，不能撤销")
    state = row["state"]
    if state not in TERMINAL:
        state = "cancelled"
        _end_attempt(tx, row, state, cancel_requested=True)
    return {"job_id": job_id, "state": state}


def failure_state(job):
    if job["type"].startswith("ai_"):
        return "needs_confirmation"
    return "failed" if job["attempt"] >= job["max_attempts"] else "retry_wait"


def claim(db):
    with locked_library(db) as tx:
        # Expired AI requests are not silently re-dispatched.
        expired = (
            tx.conn.execute(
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
            tx.conn.execute(
                update(jobs)
                .where(jobs.c.id == j["id"])
                .values(
                    state=failure_state(j), lease_token=None, last_error="LEASE_EXPIRED", run_after=now()
                )
            )
        j = (
            tx.conn.execute(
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
        elif features.job_access(tx, j) is None:
            reason = "AUTHORIZATION_CHANGED"
        if reason:
            tx.conn.execute(update(jobs).where(jobs.c.id == j["id"]).values(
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
        tx.conn.execute(update(jobs).where(jobs.c.id == j["id"]).values(**lease))
        tx.flush_head()
        return {**j, **lease}


def renew(db, job):
    with locked_library(db) as tx:
        if tx.epoch != job["epoch"]:
            return False
        changed = tx.conn.execute(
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
        j, _ = fenced(tx, job)
        _end_attempt(tx, j, failure_state(j), phase="error", last_error=code, lease_token=None,
                     run_after=now() + timedelta(seconds=2 if j["attempt"] == 1 else 10))

    try:
        internal(db, job["epoch"], command)
    except Problem:
        pass
