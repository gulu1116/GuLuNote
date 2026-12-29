"""历史映射只供读取，执行命令仍须核对当前世代。"""

from collections import defaultdict
from types import SimpleNamespace

from sqlalchemy import func, select
from app.core.errors import Problem, require
from app.core.types import iso
from app.infrastructure.schema import history_epochs, jobs
from . import sources, task_history
from .schema import providers, requests, sessions, knowledge_cards, operations, analyses, citations


def readable(table, library):
    known = select(history_epochs.c.epoch).where(history_epochs.c.library_id == library["id"])
    origin = (table.c.library_id == library["id"]) & (
        (table.c.epoch == library["epoch"]) | table.c.epoch.in_(known)
    )
    if table is requests:
        job = jobs.alias()
        # 同名服务、同一会话标题都不是归属依据。只关联原请求的历史作业。
        owner = select(job.c.id).where(
            job.c.id == table.c.job_id, job.c.library_id == table.c.library_id,
            job.c.epoch == table.c.epoch,
            job.c.payload_json["request_id"].as_string() == table.c.id,
        ).correlate(table).exists()
        foreign = select(sessions.c.id).where(
            sessions.c.id == table.c.session_id, ~readable(sessions, library)
        ).correlate(table).exists()
        return origin & owner & ~foreign
    if table in (knowledge_cards, operations):
        parent = select(requests.c.id).where(
            readable(requests, library), requests.c.id == table.c.request_id
        )
        if table is operations:
            parent = parent.join(analyses, analyses.c.id == requests.c.id).where(
                requests.c.epoch == table.c.epoch, analyses.c.note_id == table.c.note_id)
        return origin & parent.correlate(table).exists()
    return origin


def summarize_jobs(conn, library, rows):
    prefixes = {"ai_question": "问答：", "ai_analysis": "笔记分析："}
    ids = [r["id"] for r in rows if r["type"] in prefixes]
    provider_ids = {r["provider"].get("provider_id") for r in rows if r["provider"]}
    questions = {}
    if ids:
        for job_id, question, scope in conn.execute(
            select(requests.c.job_id, requests.c.question, requests.c.scope_json).where(
                requests.c.library_id == library["id"], requests.c.epoch == library["epoch"],
                requests.c.job_id.in_(ids),
            )
        ):
            questions.setdefault(job_id, (question, scope))
    names = dict(conn.execute(
        select(providers.c.id, providers.c.display_name).where(
            providers.c.library_id == library["id"], providers.c.id.in_(provider_ids))
    ).all()) if provider_ids else {}
    for row in rows:
        provider = row.pop("provider")
        kind = row["type"]
        if kind in prefixes:
            title, scope = questions.get(row["id"], (None, None))
            row["summary"] = prefixes[kind] + (title or "已失效的资料")[:100]
            if kind == "ai_analysis" and scope and scope.get("note_ids"):
                row["result_url"] = "/notes/" + scope["note_ids"][0] + "?analysis=1"
        elif kind == "provider_test":
            prefix = "知识库能力测试：" if provider.get("agent_test") else "连接测试："
            row["summary"] = prefix + (names.get(provider.get("provider_id")) or "已删除的服务")


def selected_hashes(tx, rows):
    """Share the lookup, never the list of notes authorized for each request."""
    groups = defaultdict(dict)
    for r in rows:
        scope = r["scope_json"]
        if scope.get("kind") != "selected_notes" or set(scope) - {"kind", "note_ids", "include_archived"}:
            continue
        ids, archived = scope.get("note_ids"), scope.get("include_archived", True)
        if isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids) and type(archived) is bool:
            groups[archived][r["id"]] = ids
    result = {}
    for archived, group in groups.items():
        ids = list(dict.fromkeys(n for selected in group.values() for n in selected))
        combined = dict(kind="selected_notes", note_ids=ids, include_archived=archived)
        try:
            hashes = sources.source_hashes(tx, combined, [{"note_id": nid} for nid in ids])
        except Problem:
            # A deleted or inaccessible item must only redact its own request.
            continue
        for rid, selected in group.items():
            result[rid] = {nid: hashes[nid] for nid in selected if nid in hashes}
    return result


def readable_requests(library, *fields):
    """Join the owning job without fetching a second copy of its frozen review."""
    summary = func.json_remove(jobs.c.payload_json, "$.frozen", type_=jobs.c.payload_json.type)
    return (select(*fields, summary.label("payload_json")).select_from(requests)
            .join(jobs, jobs.c.id == requests.c.job_id).where(readable(requests, library)))


def grouped_citations(conn, request_ids):
    evidence = defaultdict(list)
    for row in conn.execute(select(citations).where(citations.c.request_id.in_(request_ids))).mappings():
        evidence[row["request_id"]].append(dict(row))
    return evidence


def snapshots(conn, library, ids, *, include_evidence=True):
    ids = list(ids)
    if not ids:
        return
    query = readable_requests(
        library, requests, jobs.c.state.label("job_state"), jobs.c.last_error, jobs.c.phase,
        jobs.c.progress_current, jobs.c.progress_total,
    ).where(requests.c.id.in_(ids))
    found = {r["id"]: r for r in conn.execute(query).mappings()}
    evidence = grouped_citations(conn, found)
    results = {a["id"]: a for a in conn.execute(
        select(analyses).where(analyses.c.id.in_(found))
    ).mappings()}
    tx = SimpleNamespace(conn=conn, lid=library["id"], library=library)
    hashes = selected_hashes(tx, (found[id] for id in evidence))
    for id in ids:
        r = found.get(id)
        require(r, "NOT_FOUND", "请求不存在", 404)
        data = {k: r[k] for k in (
            "id", "epoch", "dispatch_state", "session_id", "state", "result_json",
            "kind", "job_id", "question", "scope_json", "provider_id",
        )}
        payload = r["payload_json"]
        data.update(
            created_at=iso(r["created_at"]), provider_revision=str(r["provider_revision"]),
            phase=r["phase"], progress_current=int(r["progress_current"]),
            progress_total=int(r["progress_total"]), context_summary=payload.get("context_summary"),
            selection=payload.get("selection"), target=payload.get("target"),
            workflow=payload.get("workflow", "general"), provider_snapshot=payload.get("provider_snapshot"),
            scope_label=payload.get("scope_label", "之前选择的资料范围"),
        )
        if payload.get("apply_origin") and r["epoch"] == library["epoch"] and r["state"] == "completed":
            data["apply_origin"] = payload["apply_origin"]
        if r["last_error"]:
            data["error"] = r["last_error"]
        if r["state"] in {"queued", "generating"} and r["job_state"] in {"failed", "needs_confirmation", "cancelled"}:
            data.update(state=r["job_state"], error=r["last_error"])

        ev = evidence[id]
        tasks = task_history.resolve(tx, r, ev)
        allowed = hashes.get(id)
        for e in ev:
            try:
                if e["source_kind"] == "task" and r["state"] == "completed":
                    _, unchanged = task_history.compare(tasks, e["source_id"])
                    require(unchanged, "SOURCES_CHANGED", "待办内容已变化")
                else:
                    if allowed is None:
                        allowed = sources.source_hashes(tx, r["scope_json"], ev)
                    sources.validate(tx, r, [e], allowed=allowed)
            except Problem:
                e.update(excerpt="", title="", path_json=[], metadata_json=None, state="unavailable")
                data["selection"] = None
                data.pop("apply_origin", None)
                if r["dispatch_state"] == "late":
                    data["result_json"] = None
            e["source_revision"] = str(e["source_revision"])
        selection = data["selection"]
        if selection and not any(e["state"] == "active" and e["note_id"] == selection.get("note_id")
                                 for e in ev):
            data["selection"] = None
        if include_evidence:
            if r["scope_json"].get("include_global"):
                ev.sort(key=lambda e: int(e["evidence_id"][1:]))
            data["evidence"] = ev
        if a := results.get(id):
            data["analysis"] = dict(a, source_revision=str(a["source_revision"]),
                                    tree_revision=str(a["tree_revision"]))
        yield data
