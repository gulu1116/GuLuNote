"""Debounced, opt-in note rules. Every dispatch checks the current rule again."""

from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from app.modules import features
from sqlalchemy import select, update, func
from app.core.errors import require, Problem
from app.core.types import Command, now, uid, digest
from .commands import Analysis, ApplySelection
from app.infrastructure.schema import jobs
from app.worker.queue import enqueue, enqueue_many, publish
from app.worker.registry import handlers
from app.modules.notes import service as notes
from app.modules.catalog.schema import closure, note_tags, tags
from .rule_access import approved, validate_job
from .schema import rules, requests, analyses


def keywords_match(rule, note):
    if not rule["keywords_json"]:
        return True
    text = (note["title"] + "\n" + note["markdown"]).casefold()
    return all(isinstance(word, str) and word.casefold() in text for word in rule["keywords_json"])


def matches(tx, rule, note):
    in_scope = (
        tx.conn.scalar(
            select(closure.c.depth).where(
                closure.c.library_id == tx.lid,
                closure.c.ancestor_id == rule["source_folder_id"],
                closure.c.descendant_id == note["folder_id"],
            )
        )
        is not None
    )
    return (
        in_scope
        and note["state"] == "active"
        and not note.get("archived_at")
        and keywords_match(rule, note)
    )


def entry(tx, rule, note, nonce):
    key = "auto:" + digest(
        [
            rule["id"],
            rule["revision"],
            note["id"],
            note["revision"],
            note["content_hash"],
            note["folder_id"],
        ]
    )
    if nonce:
        key += ":" + nonce
    return (
        {
            "rule_id": rule["id"],
            "rule_revision": int(rule["revision"]),
            "note_id": note["id"],
            "source_folder_id": note["folder_id"],
            "content_hash": note["content_hash"],
            "note_revision": note["revision"],
            "tree_revision": tx.head["tree_revision"],
        },
        key,
    )


def schedule(tx, pairs, nonce=None):
    entries = (entry(tx, rule, note, nonce) for rule, note in pairs)
    return enqueue_many(tx, "ai_auto_prepare", entries, max_attempts=1)


def on_save(tx, note, document):
    from app.infrastructure.uow import access

    session = access.get()
    if not session or not (session[3] == "POST /notes" or session[3].endswith("/content")):
        return
    if note["state"] != "active" or note.get("archived_at"):
        return
    ancestors = select(closure.c.ancestor_id).where(
        closure.c.library_id == tx.lid, closure.c.descendant_id == note["folder_id"]
    )
    candidates = tx.conn.execute(
        select(rules).where(rules.c.library_id == tx.lid, rules.c.enabled.is_(True),
                            rules.c.source_folder_id.in_(ancestors))
    ).mappings().all()
    if not candidates:
        return
    state = features.read(tx.conn, tx.library)[1]
    if not state["automation"]:
        return
    matches = (
        (rule, note) for rule in candidates
        if rule["provider_id"] in state["verified"]
        and (rule["mode"] != "organize" or not note.get("manual_folder"))
        and keywords_match(rule, note)
        and approved(tx, rule, state)
    )
    for jid in schedule(tx, matches):
        tx.conn.execute(
            update(jobs)
            .where(jobs.c.id == jid, jobs.c.state == "pending")
            .values(run_after=now() + timedelta(seconds=15))
        )


def remaining(tx, rule):
    zone = ZoneInfo(notes.setting(tx.conn, tx.lid, "timezone", tx.library["timezone"]))
    start = (
        now()
        .replace(tzinfo=timezone.utc)
        .astimezone(zone)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )
    used = tx.conn.scalar(
        select(func.count())
        .select_from(requests)
        .join(jobs, jobs.c.id == requests.c.job_id)
        .where(
            requests.c.library_id == tx.lid,
            requests.c.created_at >= start,
            jobs.c.payload_json["rule_id"].as_string() == rule["id"],
        )
    )
    return max(0, rule["daily_limit"] - used)


def pending_matches(tx, rule, limit):
    from app.modules.notes.schema import notes as rows
    from .sources import eligible

    active = ["pending", "running", "retry_wait"]
    scoped = (
        jobs.c.library_id == tx.lid,
        jobs.c.epoch == tx.epoch,
        jobs.c.payload_json["rule_id"].as_string() == rule["id"],
        jobs.c.payload_json["rule_revision"].as_integer() == rule["revision"],
    )
    pending = tx.conn.scalars(
        select(jobs.c.payload_json).where(
            *scoped, jobs.c.type.in_(["ai_auto_prepare", "ai_auto_apply"]), jobs.c.state.in_(active)
        )
    )
    seen = set()
    for payload in pending:
        origin = payload.get("apply_origin")
        if origin:
            seen.add((origin["id"], int(origin["revision"])))
        elif payload.get("note_id"):
            seen.add((payload["note_id"], payload.get("note_revision")))
    done = (
        analyses.c.state == "applied"
        if rule["mode"] == "organize"
        else requests.c.state == "completed"
    )
    seen.update(
        tx.conn.execute(
            select(analyses.c.note_id, analyses.c.source_revision)
            .join(requests, requests.c.id == analyses.c.id)
            .join(jobs, jobs.c.id == requests.c.job_id)
            .where(*scoped, jobs.c.state.in_(active) | done)
        ).tuples()
    )
    c = rows.c
    query = eligible(tx, dict(kind="folder", folder_id=rule["source_folder_id"], include_archived=False))
    if rule["mode"] == "organize":
        query = query.where(c.manual_folder.is_(False))
    columns = [c.id, c.revision, c.title, c.content_hash, c.folder_id]
    if rule["keywords_json"]:
        columns.append(c.markdown)
    else:
        # Each seen revision can suppress at most one candidate.
        query = query.limit(limit + len(seen))
    query = query.with_only_columns(*columns).order_by(c.updated_at.desc(), c.id)
    selected = []
    with tx.conn.execute(query.execution_options(yield_per=8)) as result:
        for note in result.mappings():
            if (note["id"], note["revision"]) in seen or not keywords_match(rule, note):
                continue
            selected.append({k: v for k, v in note.items() if k != "markdown"})
            if len(selected) == limit:
                break
    return selected


def preview(db, tx, rule, state):
    """Bind manual runs to the displayed revisions, skipping in-flight or finished work."""
    from app.infrastructure.edit import proof

    approval = rule["enabled"] and approved(tx, rule, state)
    require(
        approval,
        "RULE_CHANGED",
        "规则已暂停或授权已变化，请重新确认规则",
    )
    available = remaining(tx, rule)
    selected = pending_matches(tx, rule, min(20, available)) if available else []
    items = [dict(id=n["id"], revision=str(n["revision"]), title=n["title"]) for n in selected]
    signed = proof(
        db,
        tx.conn,
        tx.library,
        "run-rule",
        rule,
        [
            approval.token,
            items,
            tx.head["tree_revision"],
            available,
        ],
    )
    return dict(
        items=items,
        remaining=available,
        revision=str(rule["revision"]),
        edit_token=signed["edit_token"],
    ), selected


def prepare(db, tx, job):
    from . import service

    payload = job["payload_json"]
    try:
        approval = validate_job(tx, payload)
        rule = approval.rule
        note = notes.get(tx.conn, tx.lid, payload["note_id"])
    except Problem as exc:
        return {"skipped": exc.code}
    if (
        note["content_hash"] != payload["content_hash"]
        or note["revision"] != payload.get("note_revision")
        or tx.head["tree_revision"] != payload.get("tree_revision")
        or note["folder_id"] != payload["source_folder_id"]
        or not matches(tx, rule, note)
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
    if not remaining(tx, rule):
        return {"skipped": "已达到本规则每日篇数上限"}
    from .scope import apply_origin, edit_rows, freeze

    cmd = Analysis(operation_id=uid(), library_epoch=tx.epoch, note_id=note["id"],
                   source_revision=str(note["revision"]), provider_id=provider["id"])
    plan = service.plan(tx, cmd, "analysis", config=provider, source=note)
    plan.payload.update(rule_id=rule["id"], rule_revision=rule["revision"])
    freeze(tx, cmd, plan, approval.feature_version)
    # Suggestions may be applied manually later. Bind approval to the original revision.
    plan.payload["apply_origin"] = apply_origin(edit_rows(db, tx, [note])[note["id"]])
    plan.payload["rule_target_path"] = approval.target_path
    created = service.persist(tx, plan)
    if created.get("reused"):
        return {"skipped": "这篇笔记已有分析任务", "request_id": created["request_id"]}
    return {"request_id": created["request_id"]}


def after_analysis(tx, job, result):
    approval = validate_job(tx, job["payload_json"])
    if not approval or approval.rule["mode"] != "organize" or not result.get("coverage", {}).get("complete"):
        return
    enqueue(
        tx,
        "ai_auto_apply",
        {**job["payload_json"], "operation_id": uid()},
        "auto-apply:" + job["payload_json"]["request_id"],
        max_attempts=1,
    )


def apply_rule(tx, job):
    from .organization import apply_automatic

    rule = validate_job(tx, job["payload_json"]).rule
    a = (
        tx.conn.execute(select(analyses).where(analyses.c.id == job["payload_json"]["request_id"]))
        .mappings()
        .first()
    )
    require(a and a["state"] == "completed", "STALE_ANALYSIS", "分析已变化，请查看当前结果")
    note = notes.get(tx.conn, tx.lid, a["note_id"])
    require(
        not note["manual_folder"] and matches(tx, rule, note),
        "RULE_CHANGED",
        "用户位置已确定，自动移动已跳过",
    )
    existing = set(
        tx.conn.execute(
            select(tags.c.name)
            .join(note_tags, note_tags.c.tag_id == tags.c.id)
            .where(note_tags.c.note_id == note["id"])
        ).scalars()
    )
    if note["folder_id"] == rule["target_folder_id"] and set(rule["tag_names_json"]) <= existing:
        return {"skipped": "位置和标签已符合规则"}
    operation = Command(operation_id=job["payload_json"]["operation_id"], library_epoch=tx.epoch)
    cmd = ApplySelection(
        source_revision=str(a["source_revision"]),
        tree_revision=str(a["tree_revision"]),
        content_hash=a["content_hash"],
        folder_id=rule["target_folder_id"],
        tag_names=rule["tag_names_json"],
    )
    return apply_automatic(tx, a, cmd, note, operation.operation_id)


def run_prepare(db, job):
    return publish(db, job, lambda tx: prepare(db, tx, job))


def run_apply(db, job):
    return publish(db, job, lambda tx: apply_rule(tx, job))


notes.save_hooks.append(on_save)
handlers.update(ai_auto_prepare=run_prepare, ai_auto_apply=run_apply)
