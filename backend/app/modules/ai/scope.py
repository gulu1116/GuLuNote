"""One local materialization for preview, first submission and dispatch checks."""
from hashlib import sha256
import hmac
import json
import time
from typing import NamedTuple
from uuid import UUID, uuid5

from sqlalchemy import select, update

from app.platform.files import file_sha256
from app.core.types import digest, digest_items
from app.core.errors import Problem, require
from app.infrastructure import lan_scope
from app.infrastructure.db import row_dicts
from app.infrastructure.schema import id_key, jobs
from app.infrastructure.uow import internal, access
from app.modules import features
from app.modules.catalog.queries import paths_for
from app.modules.notes import read as notes
from app.modules.notes.proofs import note_proofs
from app.worker.jobs import fenced
from .commands import Analysis, BatchSelection, Question
from . import ACTIVE_REQUESTS, configuration, sources
from . import preparation, provider, codex, agent, rule_access, global_context
from .preparation import CHANGED
from .analysis_context import AnalysisParts, directory_index, MAX_PARTS, split_document
from .schema import analyses, requests, citations


def wire(r, p, messages, step):
    if p["kind"] == "codex":
        return codex.wire(dict(library_id=r["library_id"], provider_id=p["id"], action="invoke",
                               request_id=str(uuid5(UUID(r["id"]), str(step))), model=p["model"],
                               messages=messages, library_epoch=r["epoch"]))
    return provider.wire(p, messages)


def envelope(r, p, messages, step):
    content = wire(r, p, messages, step)
    return dict(step=step, bytes=len(content), sha256=sha256(content).hexdigest())


def _member_rows(ids, members, selected):
    for nid in ids:
        row = members[nid]
        yield dict(id=nid, revision=str(row["revision"]), folder_id=row["folder_id"],
                   hash=row["content_hash"], included=nid in selected)


def describe(tx, prepared, feature_version, directories=None, *, split=split_document):
    r, payload, p, evidence, members = prepared
    prefix, data, turns, skipped = preparation.context(tx, prepared, directories)
    folders = data.get("folders", [])
    enhanced = payload["provider_snapshot"]["agent_mode"]

    def preview(history, step):
        if enhanced:
            return envelope(r, p, agent.with_instructions(history), 16 * step)
        return envelope(r, p, history, step)

    covered = None
    if r["kind"] == "analysis":
        prompt = AnalysisParts(prefix, data, 4 if payload.get("rule_id") else MAX_PARTS, split)
        covered = prompt.covered
        payloads = [preview(prompt.part(i)[0], 2 * i) for i in range(len(prompt.parts))]
    elif evidence or (enhanced and not r["scope_json"].get("include_global")) or payload["workflow"] == "collection":
        prompt = [*prefix, {"role": "user", "content": json.dumps(data, ensure_ascii=False, sort_keys=True)}]
        payloads = [preview(prompt, 0)]
    else:
        prompt, payloads = None, []
    selected = {e["note_id"] for e in evidence if e["source_kind"] == "note"}
    ids = sorted(members)
    manifest = dict(
        request_id=r["id"], session_id=r["session_id"], purpose=payload["workflow"],
        provider=dict(id=p["id"], revision=str(p["revision"]), **payload["provider_snapshot"]),
        question=r["question"], scope=r["scope_json"], scope_label=payload["scope_label"],
        target=payload["target"], selection=payload["selection"], collection=payload["collection"],
        sources=[dict(e, source_revision=str(e["source_revision"])) for e in evidence],
        context=payload["context_summary"], history_ids=turns, history=prefix[1:],
        folders=folders, tree_revision=str(tx.head["tree_revision"]), covered_characters=covered,
        limits=dict(history_turns=3, question_characters=4000, answer_characters=6000,
                    sources=global_context.SOURCE_LIMIT if r["scope_json"].get("include_global") else sources.SOURCE_LIMIT,
                    folders=100, task_description=2000, pdf_pages=4),
        excluded=skipped + [dict(id=nid, reason="未命中或超过本次来源上限") for nid in ids if nid not in selected],
        members_digest=digest_items(_member_rows(ids, members, selected)),
        payloads=payloads, derived_steps=enhanced or len(payloads) > 1,
        rule_id=payload.get("rule_id"), rule_revision=payload.get("rule_revision"),
        authorization_version=str(tx.head["authorization_version"]),
        feature_version=feature_version,
    )
    if covered is not None:
        source = manifest["sources"][0]
        source["total_characters"] = len(source["excerpt"])
        source["excerpt"] = source["excerpt"][:covered]
        source["metadata_json"] = {**source["metadata_json"], "partial": covered < source["total_characters"]}
    return manifest, prompt, folders


def freeze(tx, cmd, prepared, feature_version, directories=None):
    payload, p = prepared.payload, prepared.provider
    view, _, _ = describe(tx, prepared, feature_version, directories)
    # 原问题、范围和选段已在业务记录内，作业只留复核所需的选项与摘要。
    options = cmd.model_dump(mode="json", exclude_none=True, exclude={
        "authorization_version", "confirmation", "expires", "edit_token",
        "selection", "question", "scope",
    })
    payload["frozen"] = dict(digest=digest(view), payloads=view["payloads"], options=options, opening=lan_scope.opening.get(),
                             config=digest([p["kind"], p["endpoint"], p["parameters_json"]]))
    return view


def originals(db, evidence):
    # Verify the exact original, not just the extracted-page cache.
    checked = set()
    for item in evidence:
        if item["source_kind"] != "pdf" or item["source_id"] in checked:
            continue
        key = item["source_id"]
        target = db.asset_root / key / "original"
        try:
            require(str(UUID(key)) == key and not target.parent.is_symlink()
                    and not target.is_symlink() and target.stat().st_size <= 20 * 1024 * 1024
                    and file_sha256(target) == item["content_hash"],
                    "SOURCES_CHANGED", CHANGED)
        except (OSError, ValueError):
            require(False, "SOURCES_CHANGED", CHANGED)
        checked.add(key)


def review(db, tx, cmd, preview=False):
    state = features.authorize(tx)
    require(preview or (cmd.confirmation and cmd.expires), "UPGRADE_REQUIRED",
            "请保留输入，升级后重新选择并预览", 409)
    require(cmd.library_id == tx.lid and cmd.library_epoch == tx.epoch
            and cmd.authorization_version == str(tx.head["authorization_version"]),
            "AUTHORIZATION_CHANGED", CHANGED, 403)
    p = configuration.provider(tx, cmd.provider_id)
    require(cmd.expected_provider_revision == str(p["revision"]), "PROVIDER_CHANGED", CHANGED)
    require(p["kind"] == "mock" or tx.source == "api" and (
        access.get()[2] or p["id"] in state["verified"]),
        "UNVERIFIED", "请在部署机确认服务", 403)
    paths = directories = None
    originals_by_id = {}
    if isinstance(cmd, BatchSelection):
        require(len(set(map(id_key, cmd.note_ids))) == len(cmd.note_ids), "INVALID_INPUT", "笔记不可重复", 422)
        rows = notes.get_many(tx.conn, tx.lid, cmd.note_ids)
        paths = paths_for(tx.conn, tx.lid, [n["folder_id"] for n in rows])
        directories = directory_index(tx)
        originals_by_id = edit_rows(tx, rows)
        selections = [(Analysis(
            operation_id=str(UUID(digest([cmd.operation_id, nid])[:32], version=4)),
            library_epoch=tx.epoch, library_id=tx.lid, provider_id=p["id"],
            note_id=nid, source_revision=str(row["revision"]), mode=cmd.mode), row)
            for nid, row in zip(cmd.note_ids, rows, strict=True)]
    else:
        if isinstance(cmd, Question):
            require("scope" in cmd.model_fields_set, "INVALID_INPUT", "请明确选择资料范围", 422)
        selections = [(cmd, None)]
    prepared, views = [], []
    for item, row in selections:
        kind = "question" if isinstance(item, Question) else "analysis"
        plan = preparation.plan(tx, item, kind, config=p, source=row, paths=paths)
        view = freeze(tx, item, plan, state["version"], directories)
        originals(db, plan.evidence)
        if isinstance(item, Analysis) or plan.payload["selection"]:
            (nid,) = plan.members  # Sign the stored key, keeping the submitted ID in the scope.
            original = originals_by_id.get(nid) or edit_rows(tx, [plan.members[nid]])[nid]
            plan.payload["apply_origin"] = apply_origin(original)
            view["origin_digest"] = digest(plan.payload["apply_origin"])
        prepared.append(plan)
        views.append(view)
    expires = int(time.time()) + 300 if preview else cmd.expires
    binding = dict(expires=expires, previews=views, operation_id=cmd.operation_id,
                   input=cmd.model_dump(mode="json", exclude={"confirmation", "expires"}),
                   configuration=prepared[0].payload["frozen"]["config"])
    # A signed summary permits a field-level explanation without caching previews.
    groups = {
        "资料或修订": ("sources", "members_digest", "target", "selection"),
        "目录或合集": ("folders", "tree_revision", "scope_label", "collection"),
        "历史": ("history_ids", "history"),
        "请求内容": ("payloads", "question", "purpose", "scope"),
        "服务或权限": ("provider", "authorization_version", "feature_version"),
    }
    checks = [digest([[v[k] for k in keys] for v in views]) for keys in groups.values()]
    signature = tx.sign("ai-scope", p, binding)["edit_token"]
    token = ".".join([*checks, signature])
    if preview:
        return dict(expires=expires, confirmation=token, previews=views)
    require(expires > time.time(), "PREVIEW_EXPIRED", "确认已到期，请重新预览")
    if not hmac.compare_digest(token.encode(), cmd.confirmation.encode()):
        prior = cmd.confirmation.split(".", len(checks))
        changed = [key for key, before, after in zip(groups, prior, checks) if before != after]
        label = "、".join(changed) or "原确认"
        raise Problem("PREVIEW_CHANGED", label + "已变化，请重新选择并预览",
                      details={"changed": changed})
    return prepared, state


class Dispatch(NamedTuple):
    request: dict
    provider: dict
    evidence: list
    prompt: AnalysisParts | list | None
    folders: list
    rule_mode: str | None


def _bound_payload(tx, job):
    payload = job["payload_json"]
    require(payload.get("frozen") and job["epoch"] == tx.epoch and job["library_id"] == tx.lid,
            "AUTHORIZATION_CHANGED", CHANGED, 403)
    return payload


def recheck(tx, job, db, split=split_document, *, request=None, state=None):
    payload = _bound_payload(tx, job)
    state = features.job_access(tx, job, state)
    require(state is not None, "AUTHORIZATION_CHANGED", CHANGED, 403)
    return _review_sources(tx, db, job["id"], payload, state, split, row=request)


def _review_sources(tx, db, job_id, payload, state, split, *, row=None):
    frozen = payload["frozen"]
    if frozen.get("opening"):
        require(lan_scope.current(db.config.root) == frozen["opening"], "LAN_DISABLED", CHANGED, 403)
    approval = rule_access.validate_job(tx, payload, state)
    identity = dict(id=payload["request_id"], library_id=tx.lid, epoch=tx.epoch, job_id=job_id)
    if row is None:
        row = tx.conn.execute(select(requests).filter_by(**identity)).mappings().first()
    elif any(row[k] != id_key(v) for k, v in identity.items()):
        row = None
    require(row and row["state"] in ACTIVE_REQUESTS, "SOURCES_CHANGED", CHANGED)
    options = frozen["options"]
    if row["kind"] == "question":
        scope = dict(row["scope_json"])
        if payload["selection"] or payload["workflow"] == "collection":
            scope.pop("include_archived", None)
        cmd = Question(**options, scope=scope, question=row["question"], selection=payload["selection"])
    else:
        cmd = Analysis(**options)
    config = None
    if approval and row["kind"] == "analysis" and approval.provider["id"] == id_key(cmd.provider_id):
        config = approval.provider
    prepared = preparation.plan(tx, cmd, row["kind"], config=config)
    r, meta, p, ev, _ = prepared
    if approval:
        rule = approval.rule
        meta.update(rule_id=rule["id"], rule_revision=rule["revision"])
    view, prompt, folders = describe(tx, prepared, payload["feature_version"], split=split)
    originals(db, ev)
    query = select(citations).where(citations.c.request_id == row["id"]).order_by(citations.c.evidence_id)
    stored = list(row_dicts(tx.conn.execute(query)))
    if row["scope_json"].get("include_global"):
        stored.sort(key=lambda e: int(e["evidence_id"][1:]))
    require(frozen["digest"] == digest(view) and frozen["payloads"] == view["payloads"] and ev == stored
            and frozen["config"] == digest([p["kind"], p["endpoint"], p["parameters_json"]])
            and all(r[k] == row[k] for k in r if k not in ("state", "dispatch_state"))
            and all(meta[k] == payload.get(k) for k in meta), "PREVIEW_CHANGED", CHANGED)
    return Dispatch(r, p, ev, prompt, folders, approval.rule["mode"] if approval else None)


def permit(db, job, p, messages, step, split):
    """Commit intent separately so a stop can still win at transport handoff."""
    rid = job["payload_json"]["request_id"]

    def record(tx, handoff=False, content=None):
        # Each boundary locks and authorizes the current row, including its exact payload.
        current, state = fenced(tx, job)
        payload = _bound_payload(tx, current)
        reviewed = _review_sources(tx, db, current["id"], payload, state, split)
        r = reviewed.request
        if content is not None:
            require(content == wire(r, reviewed.provider, messages, step), "PREVIEW_CHANGED", CHANGED)
        entry = envelope(r, p, messages, step)
        log = list(payload.get("dispatch_log", []))
        if handoff:
            require(log and log[-1] == entry, "PREVIEW_CHANGED", CHANGED)
            log[-1]["handed_off"] = True
        else:
            require(not any(i["step"] == step for i in log), "ALREADY_DISPATCHED", CHANGED)
            planned = {item["step"]: item for item in payload["frozen"]["payloads"]}
            if step in planned:
                require(entry == planned[step], "PREVIEW_CHANGED", CHANGED)
            else:
                # Only follow-up calls produced by the bounded agent or part summarizer.
                require(log and log[-1].get("handed_off") and step > log[-1]["step"]
                        and (payload["provider_snapshot"]["agent_mode"] or r["kind"] == "analysis"),
                        "PREVIEW_CHANGED", CHANGED)
            log.append(entry)
        tx.conn.execute(update(jobs).where(jobs.c.id == job["id"]).values(
            payload_json={**payload, "dispatch_log": log}))
        tx.conn.execute(update(requests).where(requests.c.id == rid).values(
            dispatch_state="handed_off" if handoff else "intent"))

    internal(db, job["epoch"], record)

    def authorize(content=None):
        internal(db, job["epoch"], lambda tx: record(tx, True, content))

    return authorize


def apply_origin(original):
    return {k: original[k] for k in (
        "id", "library_id", "library_epoch", "revision", "content_hash",
        "tree_revision", "edit_token", "authorization_version",
    )}


def edit_rows(tx, notes_to_sign):
    rows = [notes.public(n) for n in notes_to_sign]
    for row, signed in zip(rows, note_proofs(tx, rows), strict=True):
        row.update(signed, tree_revision=str(tx.head["tree_revision"]))
    return {row["id"]: row for row in rows}


def apply_inputs(tx, ids):
    """Read original grants and current notes before any changes under this head lock."""
    payload = jobs.c.payload_json
    # An absent analysis must not hide an existing grant or change its error priority.
    query = select(
        requests.c.id.label("rid"), analyses, payload["apply_origin"].label("origin"),
        payload["feature_version"].as_string().label("version"),
        payload["request_id"].as_string().label("request_id"),
    ).select_from(jobs).join(requests, requests.c.job_id == jobs.c.id).outerjoin(
        analyses, analyses.c.id == requests.c.id
    ).where(
        requests.c.id.in_(ids), requests.c.library_id == tx.lid, requests.c.epoch == tx.epoch,
        requests.c.state == "completed", jobs.c.library_id == tx.lid, jobs.c.epoch == tx.epoch,
        jobs.c.state == "succeeded")
    grants = {r.rid: r for r in tx.conn.execute(query)}
    state = features.read(tx.conn, tx.library)[1]
    note_ids = {r.origin["id"] for r in grants.values() if r.origin and r.version == state["version"]}
    try:
        current = edit_rows(tx, notes.visible_rows(tx.conn, tx.lid, note_ids, *notes.HEADER_COLUMNS))
    except Problem:
        # Preserve each item's own error and the original order of checks.
        current = {}
    return grants, state, current


def check_apply(tx, rid, cmd, inputs=None):
    from app.infrastructure.edit import check

    grants, state, rows = inputs or apply_inputs(tx, [rid])
    grant = grants.get(rid)
    origin = grant and grant.origin
    require(origin and grant.version == state["version"] and grant.request_id == rid
            and cmd.edit_token == origin["edit_token"] and cmd.library_id == origin["library_id"]
            and tx.epoch == origin["library_epoch"] and cmd.authorization_version == origin["authorization_version"],
            "EDIT_TOKEN_INVALID", "请保留输入并重新预览")
    current = rows.get(origin["id"])
    if current is None:
        # Only after grant validation, resolve the missing note's precise error.
        note = notes.get(tx.conn, tx.lid, origin["id"], body=False)
        current = edit_rows(tx, [note])[note["id"]]
    check(cmd, current, origin["revision"])
    require(current["content_hash"] == origin["content_hash"]
            and current["tree_revision"] == origin["tree_revision"], "PREVIEW_CHANGED", CHANGED)
    features.require_access(state)
    return current, grant._mapping
