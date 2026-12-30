"""Resolve rule approvals together, within the caller's transaction."""

from typing import NamedTuple

from sqlalchemy import select

from app.core.errors import require
from app.core.types import digest
from app.infrastructure.schema import row_dicts
from app.modules import features
from app.modules.catalog.queries import paths_for
from .configuration import DISPATCH_FIELDS, VERSION_FIELDS
from .schema import providers, rules


class Approval(NamedTuple):
    rule: dict
    provider: dict
    target_path: list | None
    token: str


def get_rule(tx, id):
    return dict(tx.require_row(rules, id, "自动整理规则不存在"))


def _folders(rule):
    return [fid for fid in (rule["source_folder_id"], rule["target_folder_id"]) if fid]


def _approval(tx, rule, p, folders, version):
    paths = [[(f["id"], f["name"]) for f in folders[fid]] for fid in _folders(rule)]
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
    target = rule["target_folder_id"]
    names = [f["name"] for f in folders[target]] if target else None
    return Approval(rule, p, names, token)


def save_grant(tx, rule, provider):
    token = ""
    if rule["enabled"]:
        # The save already checked both folders. Read feature defaults after the rule write.
        folders = paths_for(tx.conn, tx.lid, _folders(rule))
        version = features.permissions(tx)["version"]
        token = _approval(tx, rule, provider, folders, version).token
    features.store(tx, {"rule_scope_" + rule["id"]: token})


def approvals(tx, candidates, state=None, *, with_config=False):
    """Leave a rule out if its saved scope, provider or any folder is no longer valid."""
    by_key = {"rule_scope_" + r["id"]: r for r in candidates if r["enabled"]}
    saved = features.saved(tx.conn, tx.lid, by_key)
    active = [(r, saved[k]) for k, r in by_key.items() if saved.get(k)]
    if not active:
        return
    ids = {r["provider_id"] for r, _ in active}
    fields = DISPATCH_FIELDS if with_config else VERSION_FIELDS
    query = select(*fields).where(providers.c.id.in_(ids), providers.c.library_id == tx.lid)
    configs = {p["id"]: p for p in row_dicts(tx.conn.execute(query))}
    folders = paths_for(tx.conn, tx.lid, (fid for r, _ in active for fid in _folders(r)), unavailable="skip")
    version = (state or features.permissions(tx))["version"]
    for rule, token in active:
        p = configs.get(rule["provider_id"])
        if p and all(fid in folders for fid in _folders(rule)):
            current = _approval(tx, rule, p, folders, version)
            if current.token == token:
                yield current


def validate_job(tx, payload, state=None, *, with_config=False):
    if not payload.get("rule_id"):
        return None
    rule = features.reviewed_rule(state, payload) or get_rule(tx, payload["rule_id"])
    same = rule["enabled"] and rule["revision"] == payload["rule_revision"]
    current = same and next(approvals(tx, [rule], state, with_config=with_config), None)
    require(current, "RULE_PAUSED", "规则已暂停或变更")
    if payload.get("rule_target_path"):
        require(current.target_path == payload["rule_target_path"],
                "RULE_CHANGED", "规则目标位置已变化，请重新确认")
    return current
