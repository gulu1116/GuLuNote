"""AI 请求和后台作业必须双向对应。只允许当前资料库、当前世代的活动请求写入。"""

from sqlalchemy import and_, select, update
from app.core.errors import require
from app.infrastructure.schema import jobs, readable_epoch
from app.worker import ACTIVE_JOBS
from . import ACTIVE_REQUESTS
from .schema import requests, sessions


ACTIVE_PAIR = requests.c.state.in_(ACTIVE_REQUESTS) & jobs.c.state.in_(ACTIVE_JOBS)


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


def current_pair(tx):
    r, j = requests.c, jobs.c
    return and_(
        r.library_id == tx.lid, r.epoch == tx.epoch, owns_request(jobs), ~foreign_session(tx.library),
        ((r.kind == "question") & (j.type == "ai_question"))
        | ((r.kind == "analysis") & (j.type == "ai_analysis")),
    )


def cancel_requests(tx, id, *, by_provider=False):
    r, j = requests.c, jobs.c
    scope = current_pair(tx) & ((r.provider_id if by_provider else r.id) == id)
    # A worker can finish the attempt before updating the request, e.g. on lease expiry.
    changed = tx.conn.execute(update(requests).where(scope, ACTIVE_PAIR).values({
        r.state: "cancelled", j.state: "cancelled", j.cancel_requested: True,
    }))
    if not by_provider and not changed.rowcount:
        require(tx.conn.scalar(select(r.id).where(scope)), "NOT_FOUND", "请求不存在", 404)
