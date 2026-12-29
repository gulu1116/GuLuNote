"""设置预览和提交复用库头锁、原读取签名、操作回执。"""

import re
import time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import Request
from pydantic import Field, StrictInt
from sqlalchemy import select, update
from app.core.errors import Problem, require
from app.core.types import Counter, Expected, Input, Write
from app.infrastructure.edit import proof, check
from app.infrastructure.schema import libraries, jobs, settings
from app.infrastructure.uow import locked_tx
from app.http import response, write_command
from app.modules import features
from app.modules.ai.schema import rules, requests
from app.modules.notes.history_limit import plan
from app.worker.jobs import enqueue


class Setting(Expected):
    value: Any


class Change(Input):
    key: str
    value: Any
    expected_revision: Counter


class Preview(Write):
    expected_revision: Counter
    changes: list[Change] = Field(min_length=1, max_length=len(features.DEFAULTS))
    preset: Literal["custom"] = "custom"


class Batch(Preview):
    expires: StrictInt
    edit_token: str
    confirmed: list[str]


def valid(key, value):
    if key in features.SCOPES or key in features.ACTIONS:
        return type(value) is bool
    if key in {"version_limit", "attachment_max_bytes"}:
        return type(value) is int and 0 < value <= 2**53 - 1
    if key == "trash_retention_days":
        return type(value) is int and value in {0, 30, 90, 365}
    if key == "video_extensions":
        return isinstance(value, list) and all(
            isinstance(s, str) and re.fullmatch(r"\.[A-Za-z0-9]+", s) for s in value
        )
    if key == "timezone" and isinstance(value, str) and len(value) <= 64:
        try:
            ZoneInfo(value)
            return True
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return False


def review(db, tx, cmd, expires):
    current, state = features.read(tx.conn, tx.library)
    changes = {}
    for item in cmd.changes:
        key = item.key
        if key in changes or not valid(key, item.value):
            raise Problem("INVALID_INPUT", f"Invalid setting {key}", 422, details={"key": key})
        require(current[key]["revision"] == item.expected_revision,
                "REVISION_CONFLICT", f"Review {key}")
        changes[key] = item.value
    require(state["revision"] == cmd.expected_revision, "REVISION_CONFLICT", "Refresh settings")
    if changes.get("automation_enabled"):
        require(changes.get("ai_enabled", state["ai"]) and state["verified"],
                "DEPENDENCY_REQUIRED", "Enable AI and verify a service first", 422)
    permissions = bool(changes.keys() & set(features.SCOPES))
    # 首次修改开关时固化同代有效的继承值。换代后只允许本次明确重授的范围。
    inherited = {}
    if permissions:
        for key in features.SCOPES:
            value = current[key]
            if key not in changes and (value["source"] == "default" or
                                       state["reasons"]["ai_enabled"] == "review"):
                inherited[key] = value["effective"]
    history = plan(tx, changes["version_limit"]) if "version_limit" in changes else {}
    affected = []
    active = []
    if permissions:
        affected = sorted([list(r) for r in tx.conn.execute(select(rules.c.id, rules.c.revision)
            .where(rules.c.library_id == tx.lid, rules.c.enabled.is_(True)))])
        active = sorted([list(r) for r in tx.conn.execute(select(jobs.c.id, jobs.c.state).where(
            jobs.c.library_id == tx.lid, jobs.c.epoch == tx.epoch,
            jobs.c.state.in_(["pending", "retry_wait", "running"]),
            jobs.c.type.in_(["ai_auto_apply", "ai_auto_prepare", "ai_question", "ai_analysis", "provider_test"]),
        ))])
    # 单独重审当前额度下的清理。签入原设置修订，不创建新额度或变更通知。
    history_only = changes == {"version_limit": current["version_limit"]["value"]}
    confirm = ["settings"]
    if permissions:
        confirm.append("permissions")
    if "version_limit" in changes and (
        history_only or changes["version_limit"] < current["version_limit"]["value"]
        or any(v["remove"] for v in history.values())
    ):
        confirm.append("history")
    if changes.keys() & set(features.ACTIONS):
        confirm.append("workflows")
    if changes.get("trash_retention_days"):
        confirm.append("expiry")
    impact = dict(
        inherited=inherited, changes=changes, previous={k: current[k]["value"] for k in changes},
        history=history, pause_rules=affected, jobs=active, confirmed=confirm, expires=expires,
        offline_devices="unknown", feature_version=state["version"], operation_id=cmd.operation_id,
    )
    if history_only:
        impact["history_only"] = True
    signature = proof(db, tx.conn, tx.library, "settings", {
        "id": tx.lid, "revision": state["revision"]
    }, impact)
    return impact, signature


def store(tx, key, value):
    where = (settings.c.library_id == tx.lid) & (settings.c.key == key)
    old = tx.conn.scalar(select(settings.c.revision).where(where))
    if old is None:
        tx.conn.execute(settings.insert().values(
            library_id=tx.lid, key=key, value_json=value, revision=1
        ))
    else:
        tx.conn.execute(update(settings).where(where).values(value_json=value, revision=old + 1))
    return (old or 0) + 1


def commit(db, tx, cmd):
    impact, signature = review(db, tx, cmd, cmd.expires)
    check(cmd, signature, cmd.expected_revision)
    require(cmd.expires > time.time() and cmd.confirmed == impact["confirmed"],
            "PREVIEW_CHANGED", "Review the impact and confirm each scope")
    changes = {**impact["inherited"], **impact["changes"]}
    if impact.get("history_only"):
        revisions = {"version_limit": int(cmd.changes[0].expected_revision)}
    else:
        revisions = {k: store(tx, k, v) for k, v in changes.items()}
    if "timezone" in changes:
        tx.conn.execute(update(libraries).where(libraries.c.id == tx.lid)
                        .values(timezone=changes["timezone"]))
    if "workflows" in cmd.confirmed:
        from app.modules.reminders.service import disable

        disable(tx, changes)
        if changes.get("focus_enabled") is False:
            from app.modules.routines.focus import guard_disable
            guard_disable(tx)
        for key in features.RECORDING:
            if key in changes and changes[key] != impact["previous"][key]:
                tx.event("recording", tx.lid, key, None, None, delta={"enabled": changes[key]})

        tx.head["authorization_version"] += 1
    if "permissions" in cmd.confirmed:
        store(tx, "feature_epoch", tx.epoch)
        # 旧规则须逐条重审，不从停用状态自动恢复。
        tx.conn.execute(update(rules).where(
            rules.c.library_id == tx.lid, rules.c.enabled.is_(True)
        ).values(enabled=False, revision=rules.c.revision + 1))
        ids = [jid for jid, _ in impact["jobs"]]
        tx.conn.execute(update(jobs).where(jobs.c.id.in_(ids)).values(
            state="needs_confirmation", lease_token=None, last_error="AUTHORIZATION_CHANGED"
        ))
        tx.conn.execute(update(requests).where(requests.c.job_id.in_(ids)).values(state="cancelled"))
    job_ids = []
    pending = [(nid, item) for nid, item in impact["history"].items() if item["remove"]]
    for start in range(0, len(pending), 20):
        job_ids.append(enqueue(tx, "history_prune", {
            "revision": revisions["version_limit"], "limit": changes["version_limit"],
            "confirmed": dict(pending[start:start + 20]),
        }, f"prune:{cmd.operation_id}:{start}", max_attempts=1))
    values, state = features.read(tx.conn, tx.library)
    rev = int(state["revision"])
    if impact.get("history_only"):
        tx.event("settings", tx.lid, "history_prune", rev, rev, delta={"batches": len(job_ids)})
    else:
        tx.change("settings", tx.lid, rev, "settings_changed")
        tx.event("settings", tx.lid, "update", int(cmd.expected_revision), rev,
                 delta={"keys": sorted(changes), **(
                     {"timezone_before": impact["previous"]["timezone"],
                      "timezone_after": changes["timezone"]} if "timezone" in changes else {})})
    return dict(values=values, feature_state=state, job_ids=job_ids)


def register(app):
    db = app.state.db

    @app.post("/api/v1/settings/preview")
    def preview(cmd: Preview, request: Request):
        with db.gate.shared(), db.engine.begin() as conn:
            tx = locked_tx(db, conn)
            # Batch submissions already pass both checks inside write_command.
            require((cmd.library_id, cmd.library_epoch) == (tx.lid, tx.epoch),
                    "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
            require(cmd.authorization_version == str(tx.head["authorization_version"]),
                    "AUTHORIZATION_CHANGED", "Review permissions", 403)
            impact, signature = review(db, tx, cmd, int(time.time()) + 300)
            return response(request, {**impact, "edit_token": signature["edit_token"]}, tx.epoch)

    @app.post("/api/v1/settings/batch")
    def batch(cmd: Batch, request: Request):
        return write_command(request, cmd, lambda tx: commit(db, tx, cmd))


def register_legacy(app):
    db = app.state.db

    def refresh(tx):
        raise Problem(
            "REVISION_CONFLICT",
            "Keep your input and refresh before editing",
            details={"recovery": "refresh"},
        )

    @app.get("/api/v1/settings")
    def get_settings(request: Request):
        with db.engine.connect() as c:
            values, _ = features.read(c, db.identity(c))
        return response(request, values)

    @app.put("/api/v1/settings/{key}")
    def put_setting(key: str, cmd: Setting, request: Request):
        if key == "timezone":
            require(valid(key, cmd.value), "INVALID_INPUT", "Invalid timezone", 422)
        return write_command(request, cmd, refresh)
