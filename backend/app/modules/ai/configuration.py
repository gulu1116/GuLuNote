"""Model configuration lookup and checks shared by local management and jobs."""

from sqlalchemy import func, select, tuple_, update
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


def test_statuses(conn, library, rows, *, completed_only=False):
    """The management page shows 50 recent checks per configuration, upgrades use all completed checks."""
    versions = [(row["id"], row["revision"]) for row in rows]
    result = {id: {} for id, _ in versions}
    if not versions:
        return result
    pid = jobs.c.payload_json["provider_id"].as_string()
    revision = jobs.c.payload_json["revision"].as_integer()
    latest = jobs.c.created_at.desc(), jobs.c.id.desc()
    query = select(
        pid.label("provider_id"), jobs.c.state, jobs.c.payload_json["agent_test"].label("agent")
    ).where(
        jobs.c.library_id == library["id"], jobs.c.epoch == library["epoch"],
        jobs.c.type == "provider_test", tuple_(pid, revision).in_(versions),
    )
    if completed_only:
        query = query.where(jobs.c.state.in_(["succeeded", "failed"])).order_by(*latest)
    else:
        ranked = query.add_columns(func.row_number().over(
            partition_by=pid, order_by=latest
        ).label("position")).subquery()
        query = select(ranked.c.provider_id, ranked.c.state, ranked.c.agent).where(
            ranked.c.position <= 50
        ).order_by(ranked.c.position)
    for id, state, agent in conn.execute(query):
        result[id].setdefault(bool(agent), state)
    return result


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
