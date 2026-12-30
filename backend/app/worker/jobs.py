"""Transactional job writes for business services, independent of the dispatcher."""

from sqlalchemy import and_, bindparam, case, select, update

from app.core.errors import require
from app.core.types import now, uid
from app.infrastructure.schema import jobs
from app.infrastructure.uow import internal
from app.modules import features


def enqueue(tx, kind, payload, dedupe, max_attempts=3, *, permissions=None):
    return enqueue_many(tx, kind, [(payload, dedupe)], max_attempts, permissions=permissions)[0]


def enqueue_many(tx, kind, entries, max_attempts=3, *, permissions=None, debounce=None):
    """Under the library lock, keep the first job per key and return IDs in input order."""
    entries = list(entries)
    if not entries:
        return []
    state = None
    if features.outbound(kind):
        # Reuse only the caller’s current read under this same library lock.
        state = permissions or features.permissions(tx)
        manual = (tx.source == "api" and not payload.get("rule_id") for payload, _ in entries)
        for direct in dict.fromkeys(manual):
            if direct:
                features.require_access(state)
            else:
                require(state["automation"], "FEATURE_DISABLED", "Review automation", 403)
    keys = [key for _, key in entries]
    ids = dict(tx.conn.execute(
        select(jobs.c.dedupe_key, jobs.c.id).where(
            jobs.c.library_id == tx.lid, jobs.c.epoch == tx.epoch, jobs.c.dedupe_key.in_(keys)
        )
    ).all())
    rows, pending = [], {}
    for payload, dedupe in entries:
        if dedupe in ids:
            if debounce:
                pending[ids[dedupe]] = now() + debounce
            continue
        ids[dedupe] = uid()
        if state:
            payload = {**payload, "feature_version": state["version"]}
        created = now()
        rows.append(dict(
            id=ids[dedupe],
            library_id=tx.lid,
            epoch=tx.epoch,
            type=kind,
            payload_version=1,
            payload_json=payload,
            dedupe_key=dedupe,
            state="pending",
            phase="queued",
            attempt=0,
            max_attempts=max_attempts,
            run_after=created + debounce if debounce else created,
            cancel_requested=False,
            progress_current=0,
            progress_total=1,
            created_at=created,
        ))
    # Bound the driver's serialized parameters, especially for outbound job payloads.
    batch = 50 if state else 512
    for i in range(0, len(rows), batch):
        tx.conn.execute(jobs.insert(), rows[i:i + batch])
    if pending:
        # A duplicate may already be running, cancelled or complete.
        tx.conn.execute(update(jobs).where(
            jobs.c.id.in_(pending), jobs.c.state == "pending"
        ).values(run_after=case(pending, value=jobs.c.id)))
    return [ids[key] for key in keys]


_CLAIM = ("library_id", "epoch", "id", "type", "attempt", "lease_token")
LEASE = and_(
    *(jobs.c[k] == bindparam("held_" + k) for k in _CLAIM),
    jobs.c.state == "running", jobs.c.cancel_requested.is_(False),
)
_LOCK = select(
    jobs.c.id, jobs.c.type, jobs.c.attempt, jobs.c.max_attempts, jobs.c.lease_until,
).where(LEASE).with_for_update()
_FULL = _LOCK.add_columns(jobs.c.library_id, jobs.c.epoch, jobs.c.payload_json)
_ACCESS = _LOCK.add_columns(features.JOB_PERMISSIONS)


def lease_values(tx, job):
    if job["epoch"] != tx.epoch or job["library_id"] != tx.lid or not job["lease_token"]:
        return None
    return {"held_" + k: job[k] for k in _CLAIM}


def fenced(tx, job, *, with_payload=False, with_rule=False):
    """Only handoff and export settlement need the stored payload beyond its permissions."""
    query = _LOCK
    if with_payload:
        query = _FULL
    elif features.outbound(job["type"]):
        query = _ACCESS
    values = lease_values(tx, job)
    j = tx.conn.execute(query, values).mappings().first() if values else None
    # The lease may expire while waiting for the lock.
    require(
        j and j["lease_until"] and j["lease_until"] > now(),
        "LEASE_LOST",
        "任务已取消或被接管，旧执行结果不可发布",
    )
    state = features.job_access(tx, j, with_rule=with_rule)
    require(state is not None, "AUTHORIZATION_CHANGED", "Review permissions", 403)
    return j, state


def publish(db, job, action):
    def command(tx):
        _, permissions = fenced(tx, job, with_rule=True)
        result = action(tx, permissions) or {}
        tx.conn.execute(
            update(jobs)
            .where(jobs.c.id == job["id"])
            .values(
                state="succeeded",
                phase="completed",
                result_json=result,
                progress_current=1,
                lease_token=None,
            )
        )
        return result

    return internal(db, job["epoch"], command)
