"""AI 请求和后台作业必须双向对应。只允许当前资料库、当前世代的对应作业写入。"""

from sqlalchemy import and_, bindparam, func, select, update
from app.core.errors import require
from app.infrastructure.schema import jobs, readable_epoch
from app.worker import ACTIVE_JOBS
from . import ACTIVE_REQUESTS
from .schema import requests, sessions


ACTIVE_PAIR = requests.c.state.in_(ACTIVE_REQUESTS) & jobs.c.state.in_(ACTIVE_JOBS)
SESSION_JOIN = sessions.c.id == requests.c.session_id


def job_metadata(*exclude):
    """Only the dispatch worker needs frozen reviews and the handoff log."""
    return func.json_remove(
        jobs.c.payload_json, "$.frozen", "$.dispatch_log", *exclude, type_=jobs.c.payload_json.type
    ).label("payload_json")


def foreign_session(library):
    return select(sessions.c.id).where(
        SESSION_JOIN, ~readable_epoch(sessions, library)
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


_CURRENT = current_pair(dict(id=bindparam("lid"), epoch=bindparam("current_epoch")))
_ATTEMPT = update(requests).where(
    _CURRENT,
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


_REQUEST = _CURRENT & (requests.c.id == bindparam("target"))
_CANCEL = update(requests).where(ACTIVE_PAIR).values({
    requests.c.state: "cancelled", jobs.c.state: "cancelled", jobs.c.cancel_requested: True,
})
_CANCEL_ONE = _CANCEL.where(_REQUEST)
_EXISTS = select(requests.c.id).where(_REQUEST)
# Let MySQL start with a small active range or look up each matching request's job by ID.
# A library-wide job scan decodes every other provider's JSON even for a single match.
_CANCEL_PROVIDER = _CANCEL.where(_CURRENT, requests.c.provider_id == bindparam("target")).prefix_with(
    "/*+ JOIN_INDEX(jobs PRIMARY, ix_jobs_claim) */", dialect="mysql"
)


def cancel_requests(tx, id, *, by_provider=False):
    params = dict(lid=tx.lid, current_epoch=tx.epoch, target=id)
    changed = tx.conn.execute(_CANCEL_PROVIDER if by_provider else _CANCEL_ONE, params)
    # A worker can finish the attempt before updating the request, e.g. on lease expiry.
    if not by_provider and not changed.rowcount:
        require(tx.conn.scalar(_EXISTS, params), "NOT_FOUND", "请求不存在", 404)
