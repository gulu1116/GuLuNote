"""AI 请求和后台作业必须双向对应。只允许当前资料库、当前世代的对应作业写入。"""

from sqlalchemy import and_, bindparam, func, select, update
from app.core.errors import require
from app.infrastructure.schema import jobs, readable_epoch
from app.worker import ACTIVE_JOBS
from . import ACTIVE_REQUESTS
from .schema import requests, sessions


ACTIVE_PAIR = requests.c.state.in_(ACTIVE_REQUESTS) & jobs.c.state.in_(ACTIVE_JOBS)


def job_metadata(*exclude):
    """Only the dispatch worker needs frozen reviews and the handoff log."""
    return func.json_remove(
        jobs.c.payload_json, "$.frozen", "$.dispatch_log", *exclude, type_=jobs.c.payload_json.type
    ).label("payload_json")


def foreign_session(library):
    return select(sessions.c.id).where(
        sessions.c.id == requests.c.session_id, ~readable_epoch(sessions, library)
    ).correlate(requests).exists()


def owns_request(job):
    # 同名服务、同一会话标题都不是归属依据。只关联原请求的历史作业。
    return and_(
        job.c.id == requests.c.job_id, job.c.library_id == requests.c.library_id,
        job.c.epoch == requests.c.epoch, job.c.payload_json["request_id"].as_string() == requests.c.id,
    )


def current_pair(library):
    r, j = requests.c, jobs.c
    return and_(
        r.library_id == library["id"], r.epoch == library["epoch"], owns_request(jobs), ~foreign_session(library),
        ((r.kind == "question") & (j.type == "ai_question"))
        | ((r.kind == "analysis") & (j.type == "ai_analysis")),
    )


_ATTEMPT = update(requests).where(
    current_pair(dict(id=bindparam("lid"), epoch=bindparam("current_epoch"))),
    requests.c.id == bindparam("rid"), jobs.c.id == bindparam("jid"),
    jobs.c.attempt == bindparam("claimed"),
    (jobs.c.lease_token == bindparam("token")) | jobs.c.lease_token.is_(None),
)


def update_attempt(tx, job, *conditions, **changes):
    """A late reply can outlive a revoked lease, never its original job and request."""
    return tx.conn.execute(_ATTEMPT.where(*conditions).values(**changes), dict(
        lid=tx.lid, current_epoch=tx.epoch, rid=job["payload_json"]["request_id"],
        jid=job["id"], claimed=job["attempt"], token=job["lease_token"],
    )).rowcount


def cancel_requests(tx, id, *, by_provider=False):
    r, j = requests.c, jobs.c
    scope = current_pair(tx.library) & ((r.provider_id if by_provider else r.id) == id)
    # A worker can finish the attempt before updating the request, e.g. on lease expiry.
    changed = tx.conn.execute(update(requests).where(scope, ACTIVE_PAIR).values({
        r.state: "cancelled", j.state: "cancelled", j.cancel_requested: True,
    }))
    if not by_provider and not changed.rowcount:
        require(tx.conn.scalar(select(r.id).where(scope)), "NOT_FOUND", "请求不存在", 404)
