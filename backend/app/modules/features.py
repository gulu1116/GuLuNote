"""库级设置的唯一读模型。授权按世代和开关修订隔离，不改变正文草稿的原读取。"""

from contextvars import ContextVar
from sqlalchemy import select
from app.core.errors import require
from app.core.types import digest
from app.infrastructure.schema import settings, jobs
from app.infrastructure.uow import locked_tx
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
requested_version = ContextVar("feature_version", default=None)


def read(conn, library):
    lid = library["id"]
    values = {
        k: {"value": v, "revision": "0", "source": "default"} for k, v in DEFAULTS.items()
    }
    values["timezone"]["value"] = library["timezone"]
    for key in ACTIONS:
        values[key]["value"] = key not in RECORDING and bool(library.get("action_defaults"))
    epoch = None
    for row in conn.execute(select(settings).where(settings.c.library_id == lid)).mappings():
        key = row["key"]
        if key == "feature_epoch":
            epoch = row["value_json"]
        elif key in values:
            values[key] = dict(value=row["value_json"], revision=str(row["revision"]), source="saved")

    # 升级只认同世代、同一配置修订最近成功的基础验证。绝不在此探测服务。
    configured = set()
    for p in conn.execute(select(providers).where(providers.c.library_id == lid)).mappings():
        if p["kind"] != "mock" and not (
            p["model"] and (p["secret_ref"] or p["kind"] == "codex")
        ):
            continue
        tests = conn.execute(
            select(jobs.c.state, jobs.c.payload_json)
            .where(
                jobs.c.library_id == lid, jobs.c.epoch == library["epoch"],
                jobs.c.type == "provider_test",
                jobs.c.state.in_(["succeeded", "failed"]),
                jobs.c.payload_json["provider_id"].as_string() == p["id"],
                jobs.c.payload_json["revision"].as_integer() == p["revision"],
            )
            .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
        )
        if next((s for s, data in tests if not data.get("agent_test")), None) == "succeeded":
            configured.add(p["id"])
    enabled = list(conn.scalars(select(rules.c.provider_id).where(
        rules.c.library_id == lid, rules.c.enabled.is_(True)
    )))
    ai, auto = (values[k] for k in SCOPES)
    if epoch is None and ai["source"] == "default":
        ai["value"] = bool(configured)
    if epoch is None and auto["source"] == "default":
        auto["value"] = bool(set(enabled) & configured) and ai["value"] is True
    same = epoch is None or epoch == library["epoch"]
    ai["effective"] = same and ai["value"] is True
    auto["effective"] = ai["effective"] and auto["value"] is True and bool(configured)
    ai["reason"] = "review" if not same else "configure" if not configured else ""
    auto["reason"] = "requires_verified_ai" if not ai["effective"] or not configured else ""
    version = digest([lid, library["epoch"], epoch, ai, auto, sorted(configured)])
    return values, {
        "revision": str(sum(int(v["revision"]) for v in values.values())),
        "version": version,
        "ai": ai["effective"],
        "automation": auto["effective"],
        "verified": sorted(configured),
        "enabled_rules": len(enabled),
        "reasons": {key: values[key]["reason"] for key in SCOPES},
    }


def authorize(tx, *, automatic=False):
    state = read(tx.conn, tx.library)[1]
    require(state["automation" if automatic else "ai"], "FEATURE_DISABLED",
            "Review feature settings on the host", 403)
    require(state["version"] == requested_version.get(), "AUTHORIZATION_CHANGED",
            "Refresh permissions and confirm again", 403)
    return state


def check_probe(db):
    with db.gate.shared(), db.engine.begin() as conn:
        authorize(locked_tx(db, conn))


def outbound(kind):
    return kind.startswith("ai_") or kind == "provider_test"


def authorized_job(tx, row):
    data = row["payload_json"]
    if not outbound(row["type"]):
        return True
    state = read(tx.conn, tx.library)[1]
    if not state["ai"] or data.get("feature_version") != state["version"]:
        return False
    if data.get("rule_id"):
        return state["automation"] and bool(tx.conn.scalar(select(rules.c.id).where(
            rules.c.library_id == tx.lid, rules.c.id == data["rule_id"],
            rules.c.enabled.is_(True), rules.c.revision == data["rule_revision"],
            rules.c.provider_id.in_(state["verified"]),
        )))
    return True
