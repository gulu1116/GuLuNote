"""Submit reviewed AI requests and run fenced worker jobs."""

from app.worker.registry import handlers
from app.modules import features
from sqlalchemy import select, update, delete
from app.core.types import now, uid
from app.core.errors import require, Problem
from app.infrastructure.uow import internal
from app.modules.notes import service as notes
from app.worker.queue import enqueue, publish, fenced
from app.infrastructure.schema import jobs
from .analysis_context import analyze_parts, MAX_PARTS
from .configuration import provider
from .schema import requests, citations, analyses, events, operations, batches, sessions
from .provider import invoke
from . import automation, rule_access, preparation, scope, sources, workflow_generation, global_context
from .commands import Analysis

NO_MATCHES = "本次检索未找到足够依据，请补充关键词或调整范围。"


def persist(tx, prepared):
    r, payload, _, ev, _ = prepared
    rid, sid, kind, question = r["id"], r["session_id"], r["kind"], r["question"]
    if kind == "analysis":
        evidence = ev[0]
        existing = tx.conn.execute(
            select(requests, jobs.c.payload_json).join(analyses, analyses.c.id == requests.c.id)
            .join(jobs, jobs.c.id == requests.c.job_id).where(
                requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch,
                requests.c.provider_id == r["provider_id"],
                requests.c.provider_revision == r["provider_revision"],
                analyses.c.note_id == evidence["note_id"],
                analyses.c.source_revision == evidence["source_revision"],
                jobs.c.state.in_(["pending", "running", "retry_wait"]),
                jobs.c.payload_json["analysis_mode"].as_string() == payload["analysis_mode"],
            )
        ).mappings().first()
        if existing:
            old = existing["payload_json"]
            require(old.get("frozen") and old["frozen"]["payloads"] == payload["frozen"]["payloads"]
                    and old.get("apply_origin") == payload.get("apply_origin")
                    and old.get("rule_id") == payload.get("rule_id")
                    and old.get("rule_revision") == payload.get("rule_revision")
                    and old.get("feature_version") == features.read(tx.conn, tx.library)[1]["version"],
                    "ANALYSIS_BUSY", "这篇笔记已有不同授权的分析，请先核对")
            return dict(request_id=existing["id"], session_id=existing["session_id"],
                        state=existing["state"], job_id=existing["job_id"], reused=True)
    if kind == "question" and not tx.conn.scalar(select(sessions.c.id).where(sessions.c.id == sid)):
        tx.conn.execute(
            sessions.insert().values(
                id=sid, library_id=tx.lid, epoch=tx.epoch, title=question[:128], updated_at=now()
            )
        )
    jid = enqueue(tx, "ai_" + kind, payload, "ai:" + rid, max_attempts=1)
    tx.conn.execute(requests.insert().values(**r, job_id=jid, created_at=now()))
    if ev:
        tx.conn.execute(citations.insert(), ev)
    if kind == "analysis":
        n = prepared.members[ev[0]["note_id"]]
        tx.conn.execute(
            analyses.insert().values(
                id=rid,
                note_id=n["id"],
                source_revision=n["revision"],
                content_hash=n["content_hash"],
                tree_revision=tx.head["tree_revision"],
                state="queued",
            )
        )
    return {"request_id": rid, "session_id": sid, "state": "queued", "job_id": jid}


def prepare_automatic(db, tx, job):
    payload = job["payload_json"]
    try:
        approval = rule_access.validate_job(tx, payload)
        rule = approval.rule
        note = notes.get(tx.conn, tx.lid, payload["note_id"])
    except Problem as exc:
        return {"skipped": exc.code}
    if (
        note["content_hash"] != payload["content_hash"]
        or note["revision"] != payload.get("note_revision")
        or tx.head["tree_revision"] != payload.get("tree_revision")
        or note["folder_id"] != payload["source_folder_id"]
        or not automation.matches(tx, rule, note)
        or (rule["mode"] == "organize" and note["manual_folder"])
    ):
        return {"skipped": "笔记内容或位置已变化"}
    provider = approval.provider
    if provider["kind"] != "mock":
        test_state = tx.conn.scalar(
            select(jobs.c.state)
            .where(
                jobs.c.library_id == tx.lid,
                jobs.c.epoch == tx.epoch,
                jobs.c.type == "provider_test",
                jobs.c.payload_json["provider_id"].as_string() == provider["id"],
                jobs.c.payload_json["revision"].as_integer() == provider["revision"],
                jobs.c.payload_json["agent_test"].as_boolean().is_not(True),
            )
            .order_by(jobs.c.created_at.desc())
            .limit(1)
        )
        require(
            test_state == "succeeded",
            "PROVIDER_AUTH_REQUIRED",
            "自动分析前请完成当前模型的连接测试",
            422,
        )
    if not automation.remaining(tx, rule):
        return {"skipped": "已达到本规则每日篇数上限"}

    cmd = Analysis(operation_id=uid(), library_epoch=tx.epoch, note_id=note["id"],
                   source_revision=str(note["revision"]), provider_id=provider["id"])
    plan = preparation.plan(tx, cmd, "analysis", config=provider, source=note)
    plan.payload.update(rule_id=rule["id"], rule_revision=rule["revision"])
    scope.freeze(tx, cmd, plan, approval.feature_version)
    # Suggestions may be applied manually later. Bind approval to the original revision.
    plan.payload["apply_origin"] = scope.apply_origin(scope.edit_rows(db, tx, [note])[note["id"]])
    plan.payload["rule_target_path"] = approval.target_path
    created = persist(tx, plan)
    if created.get("reused"):
        return {"skipped": "这篇笔记已有分析任务", "request_id": created["request_id"]}
    return {"request_id": created["request_id"]}


def run_prepare(db, job):
    return publish(db, job, lambda tx: prepare_automatic(db, tx, job))


def run(db, job):
    rid = job["payload_json"]["request_id"]

    def prepare(tx):
        fenced(tx, job)
        prepared = scope.recheck(tx, job, db)
        tx.conn.execute(update(requests).where(requests.c.id == rid)
                        .values(state="generating", dispatch_state="prepared"))
        return prepared

    r, p, ev, messages, folder_context = internal(db, job["epoch"], prepare)
    agent_mode = (
        (job["payload_json"].get("analysis_mode") == "agent")
        if r["kind"] == "analysis"
        else job["payload_json"]["provider_snapshot"]["agent_mode"]
    )
    if not ev and r["kind"] == "question" and (not agent_mode or r["scope_json"].get("include_global")) and job["payload_json"].get("workflow") != "collection":
        result = {
            "answer": (
                "这个时间范围内没有匹配的任务。"
                if job["payload_json"]["context_summary"].get("task_summary") else NO_MATCHES
            ),
            "citations": [],
            "no_evidence": True,
        }
    else:
        secret = (
            (db.config.root / "secrets" / p["secret_ref"]).read_text(encoding="utf-8") if p["secret_ref"] else ""
        )
        try:
            from . import agent, codex

            def verified(tx, request):
                _, provider_row, evidence, _, _ = scope.recheck(tx, job, db)
                return provider_row, evidence

            tools = agent.KnowledgeTools(db, job, verified)

            def generate(current_messages, step=0):
                authorize = scope.permit(db, job, p, current_messages, step)
                if p["kind"] != "codex":
                    from .provider import dispatch_guard

                    if p["kind"] == "mock":
                        authorize()
                    token = dispatch_guard.set(authorize)
                    try:
                        return invoke(p, secret, current_messages, r["kind"])
                    finally:
                        dispatch_guard.reset(token)
                from uuid import UUID, uuid5

                def valid():
                    try:
                        tools.check()
                        return True
                    except Problem:
                        return False

                return codex.invoke(
                    db.config,
                    r["library_id"],
                    r["epoch"],
                    p,
                    str(uuid5(UUID(rid), str(step))),
                    current_messages,
                    valid,
                    authorize,
                )

            if r["kind"] == "analysis":

                def progress(current, total):
                    def update_progress(tx):
                        fenced(tx, job)
                        tx.conn.execute(
                            update(jobs)
                            .where(jobs.c.id == job["id"])
                            .values(
                                phase="analysis_summarizing"
                                if current == total
                                else "analysis_reading",
                                progress_current=current,
                                progress_total=total,
                            )
                        )

                    internal(db, job["epoch"], update_progress)

                # Analysis receives the full document in bounded parts. Agent reads may
                # add context but must not replace the guaranteed coverage pass.
                def analyze(messages, step=0):
                    if agent_mode:
                        return agent.run(messages, lambda m, i=0: generate(m, step * 16 + i), tools)
                    return generate(messages, step)

                result = analyze_parts(
                    messages,
                    analyze,
                    progress,
                    retry_format=False,
                    max_parts=4 if job["payload_json"].get("rule_id") else MAX_PARTS,
                )
                result["folder_context"] = folder_context
                result["source_folder_id"] = job["payload_json"].get("source_folder_id")
            else:
                result = agent.run(messages, generate, tools) if agent_mode else generate(messages)
        except (Problem, OSError) as exc:
            error_code = exc.code if isinstance(exc, Problem) else "DELIVERY_UNKNOWN"

            def failed(tx):
                tx.conn.execute(
                    update(requests)
                    .where(requests.c.id == rid, requests.c.state == "generating")
                    .values(state="needs_confirmation", result_json={"error": error_code})
                )

            internal(db, job["epoch"], failed)
            if not isinstance(exc, Problem):
                raise Problem(error_code, "交付结果待核对", 503) from exc
            raise

    def finish(tx):
        _, _, current_evidence, _, _ = scope.recheck(tx, job, db)
        # Missing-evidence is a server decision, never a provider-supplied bypass.
        result.pop("no_evidence", None)
        if r["kind"] == "question":
            require(
                isinstance(result.get("answer"), str)
                and bool(result["answer"].strip())
                and len(result["answer"]) <= 40000
                and isinstance(result.get("citations"), list)
                and all(isinstance(e, str) for e in result["citations"]),
                "PROVIDER_FORMAT",
                "回答格式不符合要求",
                422,
            )
            require(
                set(result["citations"]) <= {e["evidence_id"] for e in current_evidence},
                "INVALID_CITATION",
                "模型引用了不存在的来源",
                422,
            )
            empty = None
            if r["scope_json"].get("include_global"):
                empty = global_context.complete_list(
                    r["question"], job["payload_json"]["context_summary"], current_evidence, result)
            if not result["citations"] and job["payload_json"].get("workflow") != "collection":
                # A model's unsupported conclusion must not be presented as an
                # evidence-based answer or exposed to downstream write actions.
                reason = (
                    "模型没有给出可核对的来源。请明确要求引用原文，或换用支持引用的模型。"
                    if current_evidence
                    else NO_MATCHES
                )
                result.clear()
                result.update(answer=empty or reason, citations=[], no_evidence=True)
        else:
            from .analysis_context import validate_analysis
            validate_analysis(result, current_evidence, folder_context)
            from .classification import validate_output
            validate_output(result, folder_context)
            tx.conn.execute(
                update(analyses)
                .where(analyses.c.id == rid)
                .values(result_json=result, state="completed")
            )
        if not result.get("no_evidence"):
            workflow_generation.validate(result, job["payload_json"].get("workflow"), current_evidence)
        result["mock"] = p["kind"] == "mock"
        tx.conn.execute(
            update(requests)
            .where(requests.c.id == rid)
            .values(state="completed", dispatch_state="finished", result_json=result)
        )
        tx.conn.execute(
            events.insert().values(
                request_id=rid, event_id=1, event_type="completed", payload_json=result
            )
        )
        if r["kind"] == "analysis":
            automation.after_analysis(tx, job, result)
        return {"request_id": rid}

    try:
        publish(db, job, finish)
    except Problem as exc:
        if exc.code in {"PROVIDER_FORMAT", "INVALID_CITATION"}:
            raise
        # 已交付后停用或失权只留下待核结果，不发布为完成或触发自动应用。
        def late(tx):
            tx.conn.execute(update(requests).where(
                requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch,
                requests.c.id == rid, requests.c.dispatch_state == "handed_off",
                requests.c.state != "sources_deleted"
            ).values(dispatch_state="late", state="needs_confirmation", result_json=result))
        internal(db, job["epoch"], late)
        raise


def invalidate(tx, ids):
    sources.invalidate(tx, "note", ids)
    tx.conn.execute(delete(operations).where(operations.c.note_id.in_(ids)))
    selected = set(ids)
    for bid, items in tx.conn.execute(select(batches.c.id, batches.c.items_json)
                                      .where(batches.c.library_id == tx.lid)):
        if any(item["note_id"] in selected for item in items):
            tx.conn.execute(update(batches).where(batches.c.id == bid).values(items_json=[
                {**item, "title": "已删除笔记"} if item["note_id"] in selected else item
                for item in items
            ]))
    tx.conn.execute(delete(analyses).where(analyses.c.note_id.in_(ids)))


notes.delete_hooks.append(invalidate)

handlers.update(ai_question=run, ai_analysis=run, ai_auto_prepare=run_prepare)


def test_provider(db, job):
    def prepare(tx):
        fenced(tx, job)
        p = provider(tx, job["payload_json"]["provider_id"])
        require(
            p["revision"] == job["payload_json"]["revision"], "PROVIDER_CHANGED", "模型配置已变化"
        )
        return p

    p = internal(db, job["epoch"], prepare)
    secret = (db.config.root / "secrets" / p["secret_ref"]).read_text(encoding="utf-8") if p["secret_ref"] else ""

    def check(_content=None):
        internal(db, job["epoch"], prepare)

    def valid():
        try:
            check()
            return True
        except Problem:
            return False

    def generate(messages, step=0):
        check()
        if p["kind"] == "codex":
            from uuid import UUID, uuid5
            from . import codex

            return codex.invoke(
                db.config,
                p["library_id"],
                job["epoch"],
                p,
                str(uuid5(UUID(job["id"]), str(step))),
                messages,
                valid,
                check,
            )
        from .provider import dispatch_guard

        token = dispatch_guard.set(check)
        try:
            return invoke(p, secret, messages, "question")
        finally:
            dispatch_guard.reset(token)

    if job["payload_json"].get("agent_test"):
        from .probe import run as probe

        probe(generate, check)
    else:
        result = generate(
            [{"role": "user", "content": '连接测试，请只返回JSON：{"answer":"ok","citations":[]}'}]
        )
        require(
            isinstance(result.get("answer"), str) and bool(result["answer"].strip()), "PROVIDER_FORMAT", "模型测试返回格式不符", 422
        )

    def finish(tx):
        current = provider(tx, p["id"])
        require(current["revision"] == p["revision"], "PROVIDER_CHANGED", "模型配置已变化")
        return {"provider_id": p["id"], "revision": str(p["revision"]), "connected": True}

    publish(db, job, finish)


handlers["provider_test"] = test_provider


def cleanup_codex_auth(db, job):
    from . import codex

    internal(db, job["epoch"], lambda tx: fenced(tx, job))
    codex.call(
        db.config,
        job["library_id"],
        job["payload_json"]["provider_id"],
        "logout",
        library_epoch=job["epoch"],
        revision=job["payload_json"]["revision"],
        operation_id=job["id"],
    )
    publish(db, job, lambda tx: {"authorization_cleared": True})


handlers["codex_auth_cleanup"] = cleanup_codex_auth
