"""库级设置的唯一读模型。授权按世代和开关修订隔离，不改变正文草稿的原读取。"""

from collections import Counter
from contextvars import ContextVar
from sqlalchemy import bindparam, func, select
from sqlalchemy.dialects.mysql import insert
from app.core.errors import require
from app.core.types import digest
from app.infrastructure.schema import settings
from app.modules.ai.configuration import test_statuses
from app.modules.ai.request_jobs import job_metadata
from app.infrastructure.uow import locked_library
from app.modules.ai.schema import providers, rules

RECORDING = ("word_history_enabled", "activity_history_enabled")
ACTIONS = (
    "focus_enabled", "habits_enabled", "writing_enabled", "occasions_enabled", "handoff_enabled", *RECORDING,
    "period_enabled", "capture_enabled", "inline_todos_enabled",
    "projects_enabled", "templates_enabled", "clips_enabled", "views_enabled", "reports_enabled", "reminders_enabled",
)
DEFAULTS = {
    **dict.fromkeys(ACTIONS, False),
    "version_limit": 20,
    "trash_retention_days": 0,
    "attachment_max_bytes": 5242880,
    "timezone": "Asia/Shanghai",
    "video_extensions": [".mp4", ".webm"],
    "ai_enabled": False,
    "automation_enabled": False,
}
SCOPES = ("ai_enabled", "automation_enabled")
JOB_PERMISSIONS = job_metadata("$.context_summary", "$.selection", "$.apply_origin")
requested_version = ContextVar("feature_version", default=None)


def store(tx, values):
    """Write reviewed settings under the library lock. Even an unchanged value advances its key."""
    # MySQL 8 uses a row alias. PyMySQL executemany can repeat that alias inside VALUES.
    statement = insert(settings).values([
        dict(library_id=tx.lid, key=key, value_json=value, revision=1)
        for key, value in values.items()
    ])
    tx.conn.execute(statement.on_duplicate_key_update(
        value_json=statement.inserted.value_json, revision=settings.c.revision + 1,
    ))


def _default(library, key):
    if key == "timezone":
        return library["timezone"]
    if key in ACTIONS:
        return key not in RECORDING and bool(library.get("action_defaults"))
    return DEFAULTS.get(key)


_SETTING = select(settings.c.value_json).where(
    settings.c.library_id == bindparam("lid"), settings.c.key == bindparam("name")
)
_STORED = select(settings.c.key, settings.c.value_json).where(
    settings.c.library_id == bindparam("lid"), settings.c.key.in_(bindparam("names", expanding=True))
)
_REVIEW = _STORED.add_columns(settings.c.revision)


def saved(conn, lid, keys):
    """Stored values only, including internal scopes which have no default."""
    return dict(conn.execute(_STORED, dict(lid=lid, names=tuple(keys))).all()) if keys else {}


def setting(conn, library, key):
    """One stored value or library default. Effective outbound permissions require read()."""
    row = conn.execute(_SETTING, dict(lid=library["id"], name=key)).first()
    return row[0] if row else _default(library, key)


def _local_keys(keys):
    return (k for k in keys if k in DEFAULTS and k not in SCOPES)


def local(conn, library, *keys):
    """Read just the named local values. Outbound permissions require read()."""
    values = {k: _default(library, k) for k in _local_keys(keys)}
    values.update(saved(conn, library["id"], values))
    return values


def require_local(conn, library, feature, message, *fields):
    values = local(conn, library, feature, *fields)
    require(values[feature], "FEATURE_DISABLED", message, 403)
    return values


def _verified(conn, library):
    # 升级只认同世代、同一配置修订最近成功的基础验证。绝不在此探测服务。
    c = providers.c
    rows = conn.execute(select(c.id, c.revision, c.kind, c.model, c.secret_ref).where(c.library_id == library["id"]))
    candidates = (
        p for p in rows.mappings()
        if p["kind"] == "mock" or (p["model"] and (p["secret_ref"] or p["kind"] == "codex"))
    )
    statuses = test_statuses(conn, library, candidates, completed_only=True)
    return sorted(id for id, tests in statuses.items() if tests.get(False) == "succeeded")


def _ai_settings(conn, library, names, configured=None):
    review = "automation_enabled" in names
    values = {
        k: {"value": _default(library, k), "revision": "0", "source": "default"} for k in names
    }
    epoch = None
    params = dict(lid=library["id"], names=[*values, "feature_epoch"])
    for key, value, revision in conn.execute(_REVIEW, params):
        if key == "feature_epoch":
            epoch = value
        else:
            values[key] = dict(value=value, revision=str(revision), source="saved")
    ai = values["ai_enabled"]
    infer = epoch is None and ai["source"] == "default"
    if configured is None:
        configured = _verified(conn, library) if infer or review else []
    if infer:
        ai["value"] = bool(configured)
    same = epoch is None or epoch == library["epoch"]
    ai["effective"] = same and ai["value"] is True
    if review:
        ai["reason"] = "review" if not same else "configure" if not configured else ""
    return values, epoch, configured


def visibility(conn, library, *keys):
    """Local display flags, including effective AI visibility. Outbound work needs authorize()."""
    values, _, _ = _ai_settings(conn, library, ("ai_enabled", *_local_keys(keys)))
    return {key: row["effective" if key == "ai_enabled" else "value"] for key, row in values.items()}


def enabled_rules(conn, lid, *, revisions=False):
    r = rules.c
    query = select(r.provider_id).where(r.library_id == lid, r.enabled.is_(True))
    if not revisions:
        return dict(conn.execute(query.add_columns(func.count()).group_by(r.provider_id)).all()), []
    # One row per rule is already needed for the signed preview. Count that same set.
    enabled, affected = Counter(), []
    for pid, rid, revision in conn.execute(query.add_columns(r.id, r.revision)):
        enabled[pid] += 1
        affected.append([rid, revision])
    affected.sort()
    return enabled, affected


def read(conn, library, *, enabled=None, verified=None, details=True):
    """The settings writer may supply counts and verification from the same locked review."""
    lid = library["id"]
    names = DEFAULTS if details else (*SCOPES, "timezone")
    values, epoch, configured = _ai_settings(conn, library, names, verified)
    ai, auto = (values[k] for k in SCOPES)
    # Only older libraries without explicit preferences infer automation from live rules.
    infer = epoch is None and auto["source"] == "default" and ai["value"] is True and bool(configured)
    if enabled is None and (details or infer):
        enabled, _ = enabled_rules(conn, lid)
    if infer:
        auto["value"] = not enabled.keys().isdisjoint(configured)
    auto["effective"] = ai["effective"] and auto["value"] is True and bool(configured)
    auto["reason"] = "requires_verified_ai" if not ai["effective"] or not configured else ""
    state = {
        "version": digest([lid, library["epoch"], epoch, ai, auto, configured]),
        "ai": ai["effective"],
        "automation": auto["effective"],
        "verified": configured,
    }
    if details:
        state.update(
            revision=str(sum(int(v["revision"]) for v in values.values())),
            enabled_rules=sum(enabled.values()),
            reasons={key: values[key]["reason"] for key in SCOPES},
        )
    return values, state


def permissions(tx):
    """Current permissions and the timezone used by automatic rules in this snapshot."""
    values, state = read(tx.conn, tx.library, details=False)
    state["timezone"] = values["timezone"]["value"]
    return state


def authorize(tx, *, automatic=False):
    return require_access(permissions(tx), automatic=automatic)


def require_access(state, *, automatic=False):
    require(state["automation" if automatic else "ai"], "FEATURE_DISABLED",
            "Review feature settings on the host", 403)
    require(state["version"] == requested_version.get(), "AUTHORIZATION_CHANGED",
            "Refresh permissions and confirm again", 403)
    return state


def check_probe(db):
    with locked_library(db) as tx:
        authorize(tx)


def outbound(kind):
    return kind.startswith("ai_") or kind == "provider_test"


def reviewed_rule(state, payload):
    """A verified rule may only follow the exact revision within this transaction."""
    rule = (state or {}).get("job_rule")
    if rule and rule["id"] == payload["rule_id"] and rule["revision"] == payload["rule_revision"]:
        return rule


def job_access(tx, row, state=None, *, with_rule=False):
    """Reuse permissions only within this lock. None denies, local jobs need no settings."""
    if not outbound(row["type"]):
        return {}
    data = row["payload_json"]
    state = state or permissions(tx)
    if not state["ai"] or data.get("feature_version") != state["version"]:
        return None
    if not data.get("rule_id"):
        return state
    if not state["automation"]:
        return None
    if reviewed_rule(state, data):
        return state
    r = rules.c
    query = select(rules if with_rule else r.id).where(
        r.library_id == tx.lid, r.id == data["rule_id"], r.enabled.is_(True),
        r.revision == data["rule_revision"], r.provider_id.in_(state["verified"]),
    )
    rule = tx.conn.execute(query).mappings().first()
    if not rule:
        return None
    return {**state, "job_rule": dict(rule)} if with_rule else state
