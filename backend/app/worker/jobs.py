"""Transactional job writes for business services, independent of the dispatcher."""

from sqlalchemy import case, select, update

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
        state = permissions or features.read(tx.conn, tx.library)[1]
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


def lease_conditions(tx, job):
    c = jobs.c
    return (
        job["library_id"] == tx.lid and bool(job["lease_token"]),
        c.library_id == tx.lid, c.epoch == tx.epoch, c.id == job["id"], c.type == job["type"],
        c.attempt == job["attempt"], c.lease_token == job["lease_token"],
        c.state == "running", c.cancel_requested.is_(False),
    )


def fenced(tx, job):
    query = select(jobs).where(*lease_conditions(tx, job)).with_for_update()
    j = tx.conn.execute(query).mappings().first()
    # The lease may expire while waiting for the lock.
    require(
        j and j["lease_until"] and j["lease_until"] > now(),
        "LEASE_LOST",
        "任务已取消或被接管，旧执行结果不可发布",
    )
    state = features.job_access(tx, j)
    require(state is not None, "AUTHORIZATION_CHANGED", "Review permissions", 403)
    return j, state


def publish(db, job, action):
    def command(tx):
        _, permissions = fenced(tx, job)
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
