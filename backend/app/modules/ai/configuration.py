"""Model configuration lookup and checks shared by local management and jobs."""

from sqlalchemy import select, update
from app.core.errors import require
from app.infrastructure.schema import jobs
from .schema import providers, requests


def find(conn, lid, id):
    return conn.execute(select(providers).where(
        providers.c.id == id, providers.c.library_id == lid
    )).mappings().first()


def provider(tx, id):
    row = find(tx.conn, tx.lid, id)
    require(row, "PROVIDER_AUTH_REQUIRED", "请先选择模型配置", 422)
    return dict(row)


def check_revision(row, expected, message="模型配置已变化"):
    require(row["revision"] == int(expected), "REVISION_CONFLICT", message)


def cancel_requests(tx, id, *scope):
    active = list(tx.conn.scalars(select(requests.c.job_id).where(
        requests.c.provider_id == id, requests.c.state.in_(["queued", "generating"]), *scope
    )))
    if active:
        tx.conn.execute(update(requests).where(requests.c.job_id.in_(active)).values(state="cancelled"))
        tx.conn.execute(update(jobs).where(jobs.c.id.in_(active)).values(
            state="cancelled", cancel_requested=True
        ))
