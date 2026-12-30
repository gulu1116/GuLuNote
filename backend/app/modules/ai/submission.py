"""Persist a single reviewed question or analyses from one locked review."""

from sqlalchemy import select, tuple_

from app.core.errors import require
from app.core.types import now, uid
from app.infrastructure.schema import jobs
from app.worker import ACTIVE_JOBS
from app.worker.jobs import enqueue_many
from .commands import BatchSelection
from .schema import analyses, batches, citations, requests, sessions


def _active_analyses(tx, plans):
    # One review pins the provider, revision and mode for all its distinct notes.
    first = plans[0]
    keys = [(p.evidence[0]["note_id"], p.evidence[0]["source_revision"]) for p in plans]
    query = select(
        requests.c.id, requests.c.session_id, requests.c.state, requests.c.job_id,
        analyses.c.note_id, jobs.c.payload_json,
    ).join_from(requests, analyses, analyses.c.id == requests.c.id).join(
        jobs, jobs.c.id == requests.c.job_id
    ).where(
        requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch,
        requests.c.provider_id == first.request["provider_id"],
        requests.c.provider_revision == first.request["provider_revision"],
        tuple_(analyses.c.note_id, analyses.c.source_revision).in_(keys),
        jobs.c.state.in_(ACTIVE_JOBS),
        jobs.c.payload_json["analysis_mode"].as_string() == first.payload["analysis_mode"],
    )
    active = {}
    for row in tx.conn.execute(query):
        active.setdefault(row.note_id, row)
    return active


def persist(tx, cmd, plans, state):
    bid = uid() if isinstance(cmd, BatchSelection) else None
    request = plans[0].request
    kind, sid = request["kind"], request["session_id"]
    active = _active_analyses(tx, plans) if kind == "analysis" else {}
    if kind == "question" and not tx.conn.scalar(select(sessions.c.id).where(sessions.c.id == sid)):
        tx.conn.execute(sessions.insert().values(
            id=sid, library_id=tx.lid, epoch=tx.epoch, title=request["question"][:128], updated_at=now()
        ))

    # Review already checked unique notes. Fail in selection order before inserting any new jobs.
    results, fresh = {}, []
    for plan in plans:
        existing = active.get(plan.evidence[0]["note_id"]) if active else None
        if not existing:
            fresh.append(plan)
            continue
        old, payload = existing.payload_json, plan.payload
        require(old.get("frozen") and old["frozen"]["payloads"] == payload["frozen"]["payloads"]
                and old.get("apply_origin") == payload.get("apply_origin")
                and old.get("rule_id") == payload.get("rule_id")
                and old.get("rule_revision") == payload.get("rule_revision")
                and old.get("feature_version") == state["version"],
                "ANALYSIS_BUSY", "这篇笔记已有不同授权的分析，请先核对")
        results[plan.request["id"]] = dict(
            request_id=existing.id, session_id=existing.session_id, state=existing.state,
            job_id=existing.job_id, reused=True,
        )

    if fresh:
        entries = [(p.payload, "ai:" + p.request["id"]) for p in fresh]
        queued = enqueue_many(tx, "ai_" + kind, entries, max_attempts=1, permissions=state)
        rows = []
        for plan, jid in zip(fresh, queued, strict=True):
            r = plan.request
            rows.append(dict(r, job_id=jid, created_at=now()))
            results[r["id"]] = dict(
                request_id=r["id"], session_id=r["session_id"], state=r["state"], job_id=jid,
            )
        tx.conn.execute(requests.insert(), rows)
        evidence = [item for p in fresh for item in p.evidence]
        if evidence:
            tx.conn.execute(citations.insert(), evidence)
        if kind == "analysis":
            tx.conn.execute(analyses.insert(), [
                dict(id=e["request_id"], note_id=e["note_id"], source_revision=e["source_revision"],
                     content_hash=e["content_hash"], tree_revision=tx.head["tree_revision"], state="queued")
                for e in evidence
            ])

    if not bid:
        return results[request["id"]]
    items = [
        dict(note_id=id, title=p.evidence[0]["title"], request_id=results[p.request["id"]]["request_id"])
        for id, p in zip(cmd.note_ids, plans, strict=True)
    ]
    tx.conn.execute(batches.insert().values(
        id=bid, library_id=tx.lid, epoch=tx.epoch, provider_id=cmd.provider_id,
        items_json=items, created_at=now(),
    ))
    return {"id": bid}
