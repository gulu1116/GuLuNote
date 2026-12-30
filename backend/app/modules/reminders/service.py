"""提醒实例是持久化的站内队列。改期和投递认领都在库头锁内处理。"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import Field, StrictInt
from sqlalchemy import bindparam, delete, select

from app.core.errors import require
from app.core.types import Input, now, uid
from app.modules import features
from app.modules.tasks import dates
from .schema import reminders as r


class Rule(Input):
    anchor: Literal["start", "end", "fixed"]
    minutes: StrictInt = Field(default=0, ge=-525600, le=0)
    clock: str | None = Field(default=None, pattern="^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    at: str | None = Field(default=None, max_length=32)


def scope(library):
    return (r.c.library_id == library["id"]) & (r.c.epoch == library["epoch"])


# Only the order within one entity is visible. Follow the delivery index across a page.
_RULES = select(r.c.id, r.c.entity_id, r.c.rules).where(
    scope({"id": bindparam("lid"), "epoch": bindparam("epoch")}),
    r.c.entity_type == bindparam("kind"), r.c.entity_id.in_(bindparam("ids", expanding=True)),
).order_by(r.c.entity_id, r.c.due_at)
_DELIVERIES = _RULES.add_columns(r.c.due_at, r.c.devices)


def rows(conn, library, kind, ids, *, delivery=True):
    result = defaultdict(list)
    params = dict(lid=library["id"], epoch=library["epoch"], kind=kind, ids=list(ids))
    for row in conn.execute(_DELIVERIES if delivery else _RULES, params).mappings():
        result[row["entity_id"]].append(row)
    return result


def saved_rules(instances):
    return [Rule(**v) for item in instances for v in item["rules"]]


def fields(instances):
    return dict(
        reminder_ids=[i["id"] for i in instances],
        reminders=[rule for i in instances for rule in i["rules"]],
    )


def permissions(conn, library):
    values = features.local(conn, library, "reminders_enabled", "projects_enabled")
    enabled = values["reminders_enabled"]
    return {"task": enabled, "project": enabled and values["projects_enabled"]}


def allowed(conn, library, kind):
    return permissions(conn, library)["project" if kind == "project" else "task"]


INACTIVE_FIELDS = ("completed_at", "cancelled_at", "trashed_at", "promoted_project_id")


def active_fields(table):
    return [table.c.status, *(table.c[key] for key in INACTIVE_FIELDS if key in table.c)]


def schedule_fields(table):
    dates = ("start_date", "end_date", "due_date", "start_utc", "end_utc")
    return [table.c.id, *active_fields(table), *(table.c[k] for k in dates if k in table.c)]


def active(row):
    return row and row["status"] in ("Doing", "Todo") and not any(row.get(k) for k in INACTIVE_FIELDS)


def due(rule, row, zone):
    if rule.anchor == "fixed":
        require(rule.at and not rule.minutes, "INVALID_INPUT", "Choose a fixed reminder time", 422)
        # 绝对时刻换区时仍是同一瞬间。
        try:
            stamp = datetime.fromisoformat(rule.at)
            if stamp.tzinfo and not stamp.second and not stamp.microsecond:
                return stamp.astimezone(UTC).replace(tzinfo=None)
        except (ValueError, OverflowError):
            pass
        require(False, "INVALID_INPUT", "Check fixed reminder offset", 422)
    instant = row.get(rule.anchor + "_utc")
    if instant is None:
        day = (
            row.get("start_date")
            if rule.anchor == "start"
            else row.get("due_date") or row.get("end_date")
        )
        if not day:
            return None
        require(rule.clock, "INVALID_INPUT", "Confirm a reminder time for this date", 422)
        wall = datetime.fromisoformat(f"{day}T{rule.clock}").replace(tzinfo=ZoneInfo(zone))
        _, instant, _ = dates.parse(wall.isoformat(timespec="minutes"), zone)
    return instant + timedelta(minutes=rule.minutes)


def check_ids(instances, expected):
    require(
        (expected or []) == [item["id"] for item in instances],
        "REVISION_CONFLICT",
        "Reminders have changed. Reopen this item",
    )


def sync(tx, kind, row, rules=None, expected=None):
    """Return the retained rows, or None if new deliveries need a readback."""
    key = row["id"]
    old = rows(tx.conn, tx.library, kind, [key])[key]
    if not old and not rules:
        return old
    if rules is not None:
        check_ids(old, expected)
    if rules:
        require(
            allowed(tx.conn, tx.library, kind) and active(row),
            "FEATURE_DISABLED",
            "Reminders unavailable for this item",
            422,
        )
    return reschedule(tx, kind, row, old, rules)


def reschedule(tx, kind, row, old, rules=None):
    """Apply the locked instances. Explicit rules require prior eligibility and version checks."""
    has_input = rules is not None
    if not has_input:
        rules = saved_rules(old)
        if not active(row):
            rules = []
    prior = {i["due_at"]: i for i in old}
    grouped = defaultdict(list)
    for rule in rules:
        stamp = due(rule, row, tx.library["timezone"])
        if stamp is None and not has_input:
            continue
        require(stamp is not None, "INVALID_INPUT", "Set the associated start or end time", 422)
        data = rule.model_dump(exclude_none=True)
        if stamp not in prior or data not in prior[stamp]["rules"]:
            require(
                stamp > now() and stamp.year < 9999,
                "REMINDER_PAST",
                "Choose a future reminder or remove it",
                422,
            )
        if data not in grouped[stamp]:
            grouped[stamp].append(data)
    # 未变化的投递保持原 ID 和设备认领状态，编辑其它属性不重投。
    removed, kept = [], []
    for stamp, instance in prior.items():
        if stamp in grouped and instance["rules"] == grouped[stamp]:
            grouped.pop(stamp)
            kept.append(instance)
        else:
            removed.append(instance["id"])
    if removed:
        tx.conn.execute(delete(r).where(r.c.id.in_(removed)))
    # Kept rows are already in due order. New rows need their stored order and JSON.
    if not grouped:
        return kept
    tx.conn.execute(r.insert(), [
        dict(id=uid(), library_id=tx.lid, epoch=tx.epoch, entity_type=kind, entity_id=row["id"],
             due_at=stamp, rules=values, devices=prior[stamp]["devices"] if stamp in prior else [])
        for stamp, values in grouped.items()
    ])


def disable(tx, changes):
    if changes.get("reminders_enabled") is False:
        tx.conn.execute(delete(r).where(scope(tx.library)))
    elif changes.get("projects_enabled") is False:
        tx.conn.execute(delete(r).where(scope(tx.library), r.c.entity_type == "project"))
