"""Resolve the inputs of one rule approval together, within the caller's transaction."""

from typing import NamedTuple

from sqlalchemy import select

from app.core.errors import Problem, require
from app.core.types import digest
from app.modules import features
from app.modules.catalog.service import paths_for
from app.modules.notes import service as notes
from .configuration import provider
from .schema import rules


class Approval(NamedTuple):
    rule: dict
    provider: dict
    target_path: list | None
    feature_version: str
    token: str


def get_rule(tx, id):
    rule = (
        tx.conn.execute(select(rules).where(rules.c.id == id, rules.c.library_id == tx.lid))
        .mappings()
        .first()
    )
    require(rule, "NOT_FOUND", "自动整理规则不存在", 404)
    return dict(rule)


def grant(tx, rule, state=None):
    p = provider(tx, rule["provider_id"])
    target = rule["target_folder_id"]
    ids = [fid for fid in (rule["source_folder_id"], target) if fid]
    folders = paths_for(tx.conn, tx.lid, ids, verify=True)
    paths = [[(f["id"], f["name"]) for f in folders[fid]] for fid in ids]
    version = (state or features.read(tx.conn, tx.library)[1])["version"]
    token = digest(
        [
            tx.lid,
            tx.epoch,
            rule["id"],
            rule["revision"],
            p["id"],
            p["revision"],
            rule["mode"],
            rule["keywords_json"],
            rule["tag_names_json"],
            paths,
            rule["daily_limit"],
            str(tx.head["authorization_version"]),
            version,
        ]
    )
    names = [f["name"] for f in folders[target]] if target else None
    return Approval(rule, p, names, version, token)


def approved(tx, rule, state=None):
    saved = notes.setting(tx.conn, tx.lid, "rule_scope_" + rule["id"], None)
    if not saved:
        return None
    try:
        current = grant(tx, rule, state)
    except Problem:
        return None
    return current if current.token == saved else None


def validate_job(tx, payload):
    if not payload.get("rule_id"):
        return None
    rule = get_rule(tx, payload["rule_id"])
    current = rule["enabled"] and rule["revision"] == payload["rule_revision"] and approved(tx, rule)
    require(current, "RULE_PAUSED", "规则已暂停或变更")
    if payload.get("rule_target_path"):
        require(current.target_path == payload["rule_target_path"],
                "RULE_CHANGED", "规则目标位置已变化，请重新确认")
    return current
