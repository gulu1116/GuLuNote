"""Aggregate only explicit edits. Never store text or local life settings here."""

from collections import Counter
from datetime import timedelta

from sqlalchemy import select

from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.schema import events, heads
from app.modules import features
from app.modules.tasks.dates import local


def stats(conn, lib, start, end):
    flags = features.local(
        conn, lib,
        "timezone", "reports_enabled", "focus_enabled", "habits_enabled", "occasions_enabled", *features.RECORDING,
    )
    require(flags["reports_enabled"], "FEATURE_DISABLED", "报表已停用", 403)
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
    if flags["focus_enabled"]:
        from app.modules.routines import focus

        out["focus"] = focus.summary(conn, lib, start, end)
    if flags["habits_enabled"]:
        from app.modules.routines import habits

        out["habits"] = habits.summary(conn, lid, flags["timezone"], start, end)
    if flags["occasions_enabled"]:
        from app.modules.occasions.dates import occurrence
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
    include_words = flags["word_history_enabled"]
    include_activity = flags["activity_history_enabled"]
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
