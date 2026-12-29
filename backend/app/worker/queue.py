from datetime import timedelta
from sqlalchemy import select, update
from app.core.errors import Problem, require
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.modules import features
from app.infrastructure.uow import internal, locked_tx

TERMINAL = {"succeeded", "failed", "cancelled", "needs_confirmation"}


def enqueue(tx, kind, payload, dedupe, max_attempts=3):
    return enqueue_many(tx, kind, [(payload, dedupe)], max_attempts)[0]


def enqueue_many(tx, kind, entries, max_attempts=3):
    """Under the library lock, keep the first job per key and return IDs in input order."""
    entries = list(entries)
    if not entries:
        return []
    state = None
    if features.outbound(kind):
        state = features.read(tx.conn, tx.library)[1]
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
    rows = []
    for payload, dedupe in entries:
        if dedupe in ids:
            continue
        ids[dedupe] = uid()
        if state:
            payload = {**payload, "feature_version": state["version"]}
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
            run_after=now(),
            cancel_requested=False,
            progress_current=0,
            progress_total=1,
            created_at=now(),
        ))
    if rows:
        tx.conn.execute(jobs.insert(), rows)
    return [ids[key] for key in keys]


def claim(db):
    with db.gate.shared():
        with db.engine.begin() as c:
            tx = locked_tx(db, c)
            # Expired AI requests are not silently re-dispatched.
            expired = (
                c.execute(
                    select(jobs)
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
                state = (
                    "needs_confirmation"
                    if j["type"].startswith("ai_")
                    else ("failed" if j["attempt"] >= j["max_attempts"] else "retry_wait")
                )
                c.execute(
                    update(jobs)
                    .where(jobs.c.id == j["id"])
                    .values(
                        state=state, lease_token=None, last_error="LEASE_EXPIRED", run_after=now()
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
            if j and j["type"] in ("ai_question", "ai_analysis"):
                from app.modules.ai.scope import recheck

                try:
                    recheck(tx, j, db)
                except Problem as error:
                    c.execute(update(jobs).where(jobs.c.id == j["id"]).values(
                        state="needs_confirmation", last_error=error.code))
                    tx.flush_head()
                    return None
            if j and not features.authorized_job(tx, j):
                c.execute(update(jobs).where(jobs.c.id == j["id"]).values(
                    state="needs_confirmation", last_error="AUTHORIZATION_CHANGED"
                ))
                tx.flush_head()
                return None
            if j:
                j = dict(j)
                j.update(
                    state="running",
                    attempt=j["attempt"] + 1,
                    lease_token=uid(),
                    lease_until=now() + timedelta(seconds=60),
                    heartbeat_at=now(),
                )
                c.execute(
                    update(jobs)
                    .where(jobs.c.id == j["id"])
                    .values(
                        **{
                            k: j[k]
                            for k in [
                                "state",
                                "attempt",
                                "lease_token",
                                "lease_until",
                                "heartbeat_at",
                            ]
                        }
                    )
                )
            if j or expired:
                tx.flush_head()
    return j


def renew(db, job):
    with db.gate.shared():
        with db.engine.begin() as c:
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


def fenced(tx, job):
    j = (
        tx.conn.execute(select(jobs).where(jobs.c.id == job["id"]).with_for_update())
        .mappings()
        .one()
    )
    require(
        j["state"] == "running"
        and j["lease_token"] == job["lease_token"]
        and j["lease_until"] > now()
        and not j["cancel_requested"]
        and j["epoch"] == tx.epoch,
        "LEASE_LOST",
        "任务已取消或被接管，旧执行结果不可发布",
    )
    require(features.authorized_job(tx, j), "AUTHORIZATION_CHANGED", "Review permissions", 403)
    return j


def publish(db, job, action):
    def command(tx):
        fenced(tx, job)
        result = action(tx) or {}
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


def fail(db, job, code):
    def command(tx):
        j = fenced(tx, job)
        state = "failed" if j["attempt"] >= j["max_attempts"] else "retry_wait"
        if j["type"].startswith("ai_"):
            state = "needs_confirmation"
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
