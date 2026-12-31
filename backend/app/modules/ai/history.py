"""历史映射只供读取，执行命令仍须核对当前世代。"""

from collections import defaultdict
from functools import lru_cache
from operator import itemgetter

from sqlalchemy import and_, bindparam, case, func, select
from app.infrastructure.pagination import offset_page
from app.infrastructure.uow import ReadContext
from app.core.errors import Problem, require
from app.core.types import canonical, iso
from app.infrastructure.schema import contains_pattern, id_key, jobs, readable_epoch, row_dicts
from app.modules.notes import read as notes
from app.modules.notes.schema import notes as note_table
from app.modules.notes.scope import validate_scope
from . import ACTIVE_REQUESTS, global_extras, sources, task_history
from .commands import BATCH_LIMIT
from .request_jobs import ACTIVE_PAIR, SESSION_JOIN, foreign_session, job_metadata, owns_request
from .schema import (
    analyses, batches, citations, knowledge_cards, operations, organization_drafts, providers, requests, sessions,
)


job_summary = job_metadata()


def _request_scope(library):
    return readable_epoch(requests, library) & ~foreign_session(library)


def readable_requests(library, *fields):
    return (select(*fields).select_from(requests)
            .join(jobs, owns_request(jobs)).where(_request_scope(library)))


def readable(table, library):
    if table is requests:
        job = jobs.alias()
        owner = select(job.c.id).where(owns_request(job)).correlate(table).exists()
        return _request_scope(library) & owner
    origin = readable_epoch(table, library)
    if table in (knowledge_cards, operations):
        parent = select(requests.c.id).where(
            readable(requests, library), requests.c.id == table.c.request_id
        )
        if table is operations:
            parent = parent.join(analyses, analyses.c.id == requests.c.id).where(
                requests.c.epoch == table.c.epoch, analyses.c.note_id == table.c.note_id)
        return origin & parent.correlate(table).exists()
    return origin


# Reuse statement structure only. Library, epoch, request and cursor come from this read.
_SCOPE = dict(id=bindparam("lid"), epoch=bindparam("epoch"))
_JOB_PREFIXES = {"ai_question": "问答：", "ai_analysis": "笔记分析："}


def _job_query():
    j, r, p = jobs.c, requests.c, providers.c
    take = bindparam("take")
    keys = (select(j.id, j.created_at).where(j.library_id == _SCOPE["id"], j.epoch == _SCOPE["epoch"])
            .order_by(j.created_at.desc(), j.id).offset(bindparam("start")).limit(take).subquery())
    # The lookahead row proves that another page exists. Leave its potentially large result unread.
    position = func.row_number().over(order_by=(keys.c.created_at.desc(), keys.c.id))
    page = select(keys.c.id, position.label("position")).subquery()
    testing = j.type == "provider_test"
    return (
        select(
            page.c.position, j.id, j.type, j.state, j.phase, j.last_error, j.result_json, j.created_at,
            func.left(r.question, 100).label("question"),
            case((j.type == "ai_analysis", r.scope_json["note_ids", 0])).label("note"),
            case((testing, j.payload_json["agent_test"])).label("agent"),
            p.display_name,
        )
        .select_from(page).outerjoin(jobs, and_(j.id == page.c.id, page.c.position < take))
        .outerjoin(requests, and_(j.type.in_(_JOB_PREFIXES), owns_request(jobs), ~foreign_session(_SCOPE)))
        .outerjoin(providers, and_(
            testing, p.library_id == j.library_id, p.id == j.payload_json["provider_id"].as_string(),
        ))
    )


_JOBS = _job_query()


def job_page(conn, library, cursor, limit, secret):
    def fetch(start, take):
        args = dict(lid=library["id"], epoch=library["epoch"], start=start, take=take)
        # Sorting a single JSON result larger than MySQL’s sort buffer can fail the whole poll.
        return sorted(row_dicts(conn.execute(_JOBS, args)), key=itemgetter("position"))

    result = offset_page(fetch, cursor, limit, "jobs", secret)
    for item in result["items"]:
        del item["position"]
        question, note = item.pop("question"), item.pop("note")
        agent, provider = item.pop("agent"), item.pop("display_name")
        item["created_at"] = iso(item["created_at"])
        kind = item["type"]
        if kind in _JOB_PREFIXES:
            item["summary"] = _JOB_PREFIXES[kind] + (question or "已失效的资料")
            if note is not None:
                item["result_url"] = "/notes/" + note + "?analysis=1"
        elif kind == "provider_test":
            prefix = "知识库能力测试：" if agent else "连接测试："
            item["summary"] = prefix + (provider or "已删除的服务")
    return result


def _snapshot_hashes(tx, found, evidence, note):
    """Share the lookup, never the list of notes authorized for each request."""
    selected, groups = {}, defaultdict(list)
    for rid, refs in evidence.items():
        row = found[rid]
        if row["state"] == "completed" and all(e["source_kind"] == "task" for e in refs):
            continue  # Compared by task_history in the original scope.
        scope = row["scope_json"]
        if scope.get("kind") not in ("selected_notes", "selected_objects"):
            groups[canonical(scope)].append(rid)
            continue
        try:
            selection = sources.note_selection(scope)
            if selection:
                validate_scope(selection)
                chosen = {id_key(n) for n in selection["note_ids"]}
                selected[rid] = chosen, selection.get("include_archived", True)
        except Problem:
            continue  # Let the ordinary per-request validator handle invalid scopes.

    result = {}
    visible = {note["id"]: note} if note else {}
    ids = {nid for chosen, _ in selected.values() for nid in chosen if nid not in visible}
    c = note_table.c
    rows = notes.visible_rows(tx.conn, tx.lid, ids, c.id, c.content_hash, c.archived_at)
    visible.update((n["id"], n) for n in rows)
    for rid, (chosen, archived) in selected.items():
        if chosen <= visible.keys():
            result[rid] = {
                n: visible[n]["content_hash"] for n in chosen if archived or visible[n]["archived_at"] is None
            }

    for group in groups.values():
        if len(group) == 1:
            continue
        scope = found[group[0]]["scope_json"]
        refs = [e for rid in group for e in evidence[rid]
                if found[rid]["state"] != "completed" or e["source_kind"] != "task"]
        try:
            allowed = sources.source_hashes(tx, scope, refs)
        except Problem:
            continue
        result.update(dict.fromkeys(group, allowed))
    return result


def grouped_citations(conn, request_ids, *fields, source_kind=None, check_only=False):
    evidence = defaultdict(list)
    c = citations.c
    if check_only:
        # Note checks use content hashes. Task and global citations may need their original text.
        fields = (c.note_id, c.source_kind, c.source_id, c.state, c.content_hash, c.source_revision,
                  c.title, c.metadata_json, case((c.source_kind != "note", c.excerpt)).label("excerpt"))
    query = select(c.request_id, *fields) if fields else select(citations)
    if source_kind:
        query = query.where(citations.c.source_kind == source_kind)
    rows = conn.execute(query.where(c.request_id.in_(request_ids)))
    for row in row_dicts(rows):
        evidence[row["request_id"]].append(row)
    return evidence


def _reported_state(row):
    if row["state"] in ACTIVE_REQUESTS and row["job_state"] in (
        "failed", "needs_confirmation", "cancelled",
    ):
        return row["job_state"]
    return row["state"]


_PENDING = readable_requests(
    _SCOPE, requests.c.id, requests.c.state, jobs.c.state.label("job_state")
).where(requests.c.id == bindparam("rid"))


def event_pending(conn, library, id):
    row = conn.execute(_PENDING, dict(lid=library["id"], epoch=library["epoch"], rid=id)).mappings().first()
    require(row and row["id"] == id, "NOT_FOUND", "请求不存在", 404)
    return _reported_state(row) in ACTIVE_REQUESTS


def _with_snapshots(query):
    return query.add_columns(
        requests, jobs.c.state.label("job_state"), jobs.c.last_error, jobs.c.phase,
        jobs.c.progress_current, jobs.c.progress_total, job_summary, analyses,
    ).outerjoin(analyses, analyses.c.id == requests.c.id)


_SNAPSHOTS = _with_snapshots(
    readable_requests(_SCOPE).where(requests.c.id.in_(bindparam("ids", expanding=True)))
)


def _page_requests(page, *fields):
    """Resolve IDs already selected by readable_requests in the same statement."""
    return (
        select(*fields).select_from(page)
        .join(requests, requests.c.id == page.c.id)
        .join(jobs, jobs.c.id == requests.c.job_id)
    )


def _page_snapshots(page, *fields):
    return _with_snapshots(_page_requests(page, *fields))


def _history_queries():
    r = requests.c
    session, cursor, stamp = bindparam("sid"), bindparam("cursor"), bindparam("stamp")
    base = select(r.id, r.created_at).where(
        readable(requests, _SCOPE), r.kind == "question",
        session.is_(None) | (r.session_id == session),
    )
    older = stamp.is_(None) | (r.created_at < stamp) | ((r.created_at == stamp) & (r.id < cursor))
    # Count at most one extra authorized key. Never read the extra answer or sort JSON.
    keys = (base.where(older)
            .order_by(r.created_at.desc(), r.id.desc()).limit(bindparam("probe")).subquery())
    page = (select(keys.c.id, func.count().over().label("page_size"))
            .order_by(keys.c.created_at.desc(), keys.c.id.desc()).limit(bindparam("take")).subquery())
    return base.with_only_columns(r.created_at).where(r.id == cursor), _page_snapshots(page, page.c.page_size)


_CURSOR, _HISTORY = _history_queries()


def question_history(conn, library, session_id, before_id, limit):
    args = dict(lid=library["id"], epoch=library["epoch"], sid=session_id or None,
                cursor=before_id, stamp=None, probe=limit + 1, take=limit)
    if before_id:
        args["stamp"] = conn.scalar(_CURSOR, args)
        require(args["stamp"], "NOT_FOUND", "历史记录已变化，请刷新对话", 404)
    found = {r["id"]: r for r in conn.execute(_HISTORY, args).mappings()}
    ids = sorted(found, key=lambda id: (found[id]["created_at"], id))
    next_before = ids[0] if ids and found[ids[0]]["page_size"] > limit else None
    return dict(items=list(_present(conn, library, found, order=ids)), next_before=next_before)


def snapshots(conn, library, ids, *, include_evidence=True):
    ids = list(ids)
    if ids:
        args = dict(lid=library["id"], epoch=library["epoch"], ids=ids)
        found = {r["id"]: r for r in conn.execute(_SNAPSHOTS, args).mappings()}
        yield from _present(conn, library, found, order=ids, include_evidence=include_evidence)


def _present(conn, library, found, *, order=None, include_evidence=True, note=None):
    ids = found if order is None else order
    if not ids:
        return
    evidence = grouped_citations(conn, found, check_only=not include_evidence)
    tx = ReadContext(conn, library)
    hashes = _snapshot_hashes(tx, found, evidence, note)
    valid_extra = global_extras.validator(tx, (
        e for rid, group in evidence.items() if found[rid]["scope_json"].get("include_global") for e in group
    ))
    current = {(rid, source["source_id"]) for rid, source, change
               in task_history.resolve(tx, found, evidence) if change is None}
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
        data["state"] = _reported_state(r)
        if r["last_error"] or data["state"] != r["state"]:
            data["error"] = r["last_error"]

        ev = evidence[id]
        check_source = None
        for e in ev:
            try:
                if e["source_kind"] == "task" and r["state"] == "completed":
                    require((id, e["source_id"]) in current, "SOURCES_CHANGED", "待办内容已变化")
                else:
                    if check_source is None:
                        check_source = sources.validator(tx, r, ev, hashes.get(id), valid_extra)
                    check_source(e)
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
        if r[analyses.c.id] is not None:
            a = {col.name: r[col] for col in analyses.c}
            data["analysis"] = dict(a, source_revision=str(a["source_revision"]),
                                    tree_revision=str(a["tree_revision"]))
        yield data


def _analysis_queries():
    r = requests.c
    order = r.created_at.desc(), r.id.desc()
    visible = (readable_requests(_SCOPE, r.id)
               .join(analyses, analyses.c.id == r.id)
               .where(analyses.c.note_id == bindparam("nid")))
    completed = r.state == "completed"
    latest = visible.where(completed).order_by(*order).limit(1).subquery()
    role = case((ACTIVE_PAIR, "active"), (completed, "latest_success"))
    # Rank keys before loading JSON. The latest request can also be active or successful.
    ranked = visible.add_columns(
        r.created_at, role.label("role"),
        func.row_number().over(partition_by=role, order_by=order).label("in_role"),
    ).subquery().c
    overall = func.row_number().over(order_by=(ranked.created_at.desc(), ranked.id.desc()))
    winners = (select(ranked.id, ranked.role, overall.label("overall"))
               .where(ranked.in_role == 1).subquery())
    page = select(winners).where((winners.c.overall == 1) | winners.c.role.is_not(None)).subquery()
    return _page_snapshots(page, page.c.role, page.c.overall), _page_snapshots(latest)


_STATE, _SUCCESS = _analysis_queries()


def analysis_state(conn, library, note_id, *, latest_only=False):
    note = notes.checked_source(conn, library["id"], note_id)
    args = dict(lid=library["id"], epoch=library["epoch"], nid=note_id)
    query = _SUCCESS if latest_only else _STATE
    found = {r["id"]: r for r in conn.execute(query, args).mappings() if r["id"]}
    items = _present(conn, library, found, include_evidence=latest_only, note=note)
    if latest_only:
        return next(items, None)
    roles = dict(current=None, active=None, latest_success=None)
    for item in items:
        row = found[item["id"]]
        if row["overall"] == 1:
            roles["current"] = item
        if row["role"]:
            roles[row["role"]] = item
    return roles


@lru_cache(maxsize=8)
def _session_query(by_workflow, by_provider, search):
    # Rank IDs before loading the last turn of each conversation. A long conversation
    # must not hide older ones or copy every answer and frozen review into the sort.
    purpose = func.coalesce(jobs.c.payload_json["workflow"].as_string(), "general")
    order = requests.c.created_at.desc(), requests.c.id.desc()
    # Share one sort. Counting a full frame keeps the total even on the first row.
    window = dict(partition_by=requests.c.session_id, order_by=order)
    ranked = (
        readable_requests(
            _SCOPE, requests.c.id, requests.c.created_at,
            func.row_number().over(**window).label("position"),
            func.count().over(**window, rows=(None, None)).label("turn_count"),
        )
        .where(
            requests.c.kind == "question",
            purpose.in_(["general", "compare", "decisions", "weekly"]),
            *([purpose == bindparam("workflow")] if by_workflow else []),
            *([requests.c.provider_id == bindparam("provider")] if by_provider else []),
        )
        .subquery()
    )
    title = func.coalesce(sessions.c.title, requests.c.question)
    # readable_requests excludes any session owned by another library or epoch.
    page = select(ranked.c.id, ranked.c.turn_count).where(ranked.c.position == 1)
    if search:
        page = (page.join(requests, requests.c.id == ranked.c.id)
                .outerjoin(sessions, SESSION_JOIN).where(title.like(bindparam("phrase"), escape="/")))
    page = (page.order_by(ranked.c.created_at.desc(), ranked.c.id.desc())
            .offset(bindparam("skip")).limit(bindparam("take")).subquery())
    return (
        _page_requests(
            page, requests.c.session_id, requests.c.epoch, requests.c.created_at,
            requests.c.provider_id, requests.c.provider_revision, requests.c.scope_json,
            page.c.turn_count, func.left(title, 128).label("session_title"), job_summary,
        )
        .outerjoin(sessions, SESSION_JOIN)
        .order_by(*order)
    )


def session_page(conn, lib, term, workflow, provider_id, offset, limit):
    query = _session_query(bool(workflow), bool(provider_id), bool(term))
    params = dict(lid=lib["id"], epoch=lib["epoch"], skip=offset, take=limit + 1,
                  workflow=workflow, provider=provider_id, phrase=contains_pattern(term))
    rows = conn.execute(query, params).mappings().all()
    items = []
    for r in rows[:limit]:
        payload = r["payload_json"]
        snapshot = payload.get("provider_snapshot", {})
        items.append(
            {
                "id": r["session_id"],
                "title": r["session_title"],
                "scope": r["scope_json"],
                "context_summary": payload.get("context_summary"),
                "origin_epoch": r["epoch"],
                "workflow": payload.get("workflow", "general"),
                "mode": "agent" if snapshot.get("agent_mode") else "basic",
                "provider_id": r["provider_id"],
                "provider_revision": str(r["provider_revision"]),
                "provider_name": snapshot.get("display_name", "之前的服务"),
                "model": snapshot.get("model", ""),
                "updated_at": iso(r["created_at"]),
                "count": r["turn_count"],
            }
        )
    return {"items": items, "next_offset": offset + limit if len(rows) > limit else None}


def recent_page(conn, lib, timestamp, offset, limit, *filters, fields=()):
    """Order and page IDs before touching large JSON payloads, even on a deep or empty page."""
    table = timestamp.table
    page = (select(table.c.id, timestamp.label("stamp")).where(readable(table, lib), *filters)
            .order_by(timestamp.desc(), table.c.id).offset(offset).limit(limit + 1).subquery())
    query = (select(*(fields or (table,))).join(page, page.c.id == table.c.id)
             .order_by(page.c.stamp.desc(), page.c.id))
    rows = conn.execute(query).mappings().all()
    return rows[:limit], offset + limit if len(rows) > limit else None


def batch_history(conn, lib, offset, limit):
    c = batches.c
    fields = c.id, func.json_length(c.items_json).label("size"), c.items_json[0].label("first"), c.created_at
    rows, next_offset = recent_page(conn, lib, c.created_at, offset, limit, fields=fields)
    items = [dict(id=r["id"], count=r["size"], first_title=r["first"]["title"] if r["size"] else "",
                  created_at=iso(r["created_at"])) for r in rows]
    return {"batch_limit": BATCH_LIMIT, "items": items, "next_offset": next_offset}


def operation_history(conn, lib, note_id, offset, limit):
    filters = [operations.c.note_id == note_id] if note_id else []
    rows, next_offset = recent_page(conn, lib, operations.c.created_at, offset, limit, *filters)
    items = [dict(r, created_at=iso(r["created_at"]),
                  can_undo=r["epoch"] == lib["epoch"] and r["state"] == "applied") for r in rows]
    return {"items": items, "next_offset": next_offset}


def batch_detail(conn, lib, id):
    c = batches.c
    batch = conn.execute(select(c.items_json, c.provider_id, c.epoch, c.created_at).where(
        c.id == id, readable(batches, lib))).mappings().first()
    require(batch, "NOT_FOUND", "整理批次不存在或知识库已恢复", 404)
    # Read saved choices for this page in one query, scoped like the single-note endpoint.
    ids = [i["request_id"] for i in batch["items_json"]]
    d = organization_drafts.c
    query = select(d.id, d.selection_json, d.revision).where(
        d.library_id == lib["id"], d.epoch == lib["epoch"], d.id.in_(ids))
    drafts = {r.id: {"selection": r.selection_json, "revision": str(r.revision)} for r in conn.execute(query)}
    items = []
    results = snapshots(conn, lib, ids, include_evidence=False)
    for item, result in zip(batch["items_json"], results, strict=True):
        selected = result["scope_json"].get("note_ids")
        require(result["epoch"] == batch["epoch"] and result["kind"] == "analysis"
                and result["provider_id"] == batch["provider_id"]
                and isinstance(selected, list) and len(selected) == 1
                and id_key(selected[0]) == id_key(item["note_id"]),
                "NOT_FOUND", "无法核对原批次", 404)
        items.append({**item, "result": result, "draft": drafts.get(item["request_id"])})
    return {"id": id, "items": items, "created_at": iso(batch["created_at"])}
