"""Model configuration lookup and checks shared by local management and jobs."""

from sqlalchemy import String, cast, func, select, tuple_, update
from app.core.errors import require
from app.infrastructure.db import library_row
from app.infrastructure.schema import id_key, jobs
from . import ACTIVE_REQUESTS
from .schema import providers, requests


def provider(tx, id):
    row = library_row(tx.conn, tx.lid, providers, id)
    require(row, "PROVIDER_AUTH_REQUIRED", "请先选择模型配置", 422)
    return dict(row)


def provider_secret(config, p):
    ref = p["secret_ref"]
    return (config.root / "secrets" / ref).read_text(encoding="utf-8") if ref else ""


def test_statuses(conn, library, rows, *, completed_only=False):
    """The management page shows 50 recent checks per configuration, upgrades use all completed checks."""
    versions = [(row["id"], row["revision"]) for row in rows]
    result = {id: {} for id, _ in versions}
    if not versions:
        return result
    pid = jobs.c.payload_json["provider_id"].as_string()
    revision = jobs.c.payload_json["revision"].as_integer()
    agent = jobs.c.payload_json["agent_test"]
    latest = jobs.c.created_at.desc(), jobs.c.id.desc()
    # For upgrades only the last completed check for each flag value matters.
    # Preserve the original JSON truth test (including old missing/null flags).
    partition = (pid, cast(agent, String)) if completed_only else pid
    query = select(
        pid.label("provider_id"), jobs.c.state, agent.label("agent"), jobs.c.created_at, jobs.c.id,
        func.row_number().over(partition_by=partition, order_by=latest).label("position"),
    ).where(
        jobs.c.library_id == library["id"], jobs.c.epoch == library["epoch"],
        jobs.c.type == "provider_test", tuple_(pid, revision).in_(versions),
    )
    if completed_only:
        query = query.where(jobs.c.state.in_(["succeeded", "failed"]))
    ranked = query.subquery().c
    query = select(ranked.provider_id, ranked.state, ranked.agent).where(
        ranked.position <= (1 if completed_only else 50)
    ).order_by(ranked.created_at.desc(), ranked.id.desc())
    for id, state, agent in conn.execute(query):
        result[id_key(id)].setdefault(bool(agent), state)
    return result


def check_revision(row, expected, message="模型配置已变化"):
    require(row["revision"] == int(expected), "REVISION_CONFLICT", message)


def revise(tx, provider, **changes):
    revision = provider["revision"] + 1
    tx.conn.execute(update(providers).where(providers.c.id == provider["id"]).values(
        revision=revision, **changes
    ))
    return str(revision)


def cancel_requests(tx, id, *scope):
    active = list(tx.conn.scalars(select(requests.c.job_id).where(
        requests.c.provider_id == id, requests.c.state.in_(ACTIVE_REQUESTS), *scope
    )))
    if active:
        tx.conn.execute(update(requests).where(requests.c.job_id.in_(active)).values(state="cancelled"))
        tx.conn.execute(update(jobs).where(jobs.c.id.in_(active)).values(
            state="cancelled", cancel_requested=True
        ))
