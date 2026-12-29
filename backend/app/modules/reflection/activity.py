"""Aggregate only explicit edits. Never store text or local life settings here."""

from collections import Counter
from datetime import UTC, timedelta
import re

from sqlalchemy import select

from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.schema import events, heads, settings
from app.modules import features
from app.modules.tasks.dates import local

MARKER = re.compile(r"(?m)^(?:## )?\[(?:快速捕捉|速记)\]\(#(?:day|capture)-[\da-f-]+\)\s*$")


def record(tx, ident, before, after, *, edited_at=None, active=True):
    if before == after:
        return
    enabled = {
        k
        for k, value in tx.conn.execute(
            select(settings.c.key, settings.c.value_json).where(
                settings.c.library_id == tx.lid, settings.c.key.in_(features.RECORDING)
            )
        )
        if value is True
    }
    if not enabled:
        return
    stamp = now()
    if edited_at is not None:
        stamp = min(stamp, edited_at.astimezone(UTC).replace(tzinfo=None))
        # Never backfill offline edits that predate the latest opt-in.
        for key, changed in tx.conn.execute(
            select(events.c.action, events.c.occurred_at).where(
                events.c.library_id == tx.lid,
                events.c.entity_type == "recording",
                events.c.occurred_at > stamp,
                events.c.action.in_(enabled),
            )
        ):
            enabled.discard(key)
    delta = {}
    if active and "activity_history_enabled" in enabled:
        delta["active"] = True
    if "word_history_enabled" in enabled:
        from app.modules.writing.service import word_count

        net = word_count(MARKER.sub("", after)) - word_count(MARKER.sub("", before))
        if net:
            delta["net"] = net
    if delta:
        tx.event("writing", ident, "edit", None, None, delta=delta, at=stamp)


def stats(conn, lib, start, end):
    flags = features.read(conn, lib)[0]
    require(flags["reports_enabled"]["value"], "FEATURE_DISABLED", "报表已停用", 403)
    stamp = now()
    today = local(stamp, lib["timezone"]).date()
    require(
        1000 <= start.year and start <= end <= today and (end - start).days < 3660,
        "INVALID_RANGE",
        "请核对统计区间，最多选择十年",
        422,
    )
    lid = lib["id"]
    version = conn.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lid))
    result = dict(
        start=str(start),
        end=str(end),
        timezone=lib["timezone"],
        as_of=iso(stamp),
        version=str(version),
        groups={},
        time={},
    )
    out = result["time"]
    if flags["focus_enabled"]["value"]:
        from app.modules.routines.focus import summary

        out["focus"] = summary(conn, lib, start, end)
    if flags["habits_enabled"]["value"]:
        from app.modules.routines.habits import summary

        out["habits"] = summary(conn, lib, start, end)
    if flags["occasions_enabled"]["value"]:
        from app.modules.occasions.routes import occurrence
        from app.modules.occasions.schema import occasions as o

        days = []
        for row in conn.execute(
            select(o).where(o.c.library_id == lid, o.c.state == "active")
        ).mappings():
            day = occurrence(row["target_date"], row["recurrence"], today)
            days.append(
                dict(
                    id=row["id"],
                    title=row["title"],
                    date=str(day),
                    left=(day - today).days,
                    repeated=row["recurrence"] != "once",
                    task=row["bindings"].get(str(day)),
                )
            )
        out["dates"] = sorted(days, key=lambda x: (x["left"] < 0, abs(x["left"]), x["title"]))
    include_words = flags["word_history_enabled"]["value"]
    include_activity = flags["activity_history_enabled"]["value"]
    if include_words or include_activity:
        history = select(
            events.c.library_day, events.c.effective_at, events.c.timezone, events.c.delta
        ).where(
            events.c.library_id == lid,
            events.c.entity_type == "writing",
            events.c.library_day.between(start - (end - start) - timedelta(days=1), end),
        )
        minutes = set()
        words = Counter()
        for day, at, zone, delta in conn.execute(history):
            if day >= start and include_words and delta.get("net"):
                words[str(day)] += delta["net"]
            if include_activity and delta.get("active"):
                minutes.add(local(at, zone).strftime("%Y-%m-%dT%H:%M"))
        if include_words:
            out["words"] = dict(sorted(words.items()))
        if include_activity:
            current = [s for s in minutes if s[:10] >= str(start)]
            hours = Counter(int(s[11:13]) for s in current)
            out["activity"] = dict(
                previous=len(minutes) - len(current),
                minutes=len(current),
                hours=[hours[h] for h in range(24)],
                days=dict(sorted(Counter(s[:10] for s in current).items())),
            )
        out["history"] = {
            k: str(day)
            for k, day, delta in conn.execute(
                select(events.c.action, events.c.library_day, events.c.delta)
                .where(
                    events.c.library_id == lid,
                    events.c.entity_type == "recording",
                )
                .order_by(events.c.occurred_at)
            )
            if delta.get("enabled")
        }
    return result
