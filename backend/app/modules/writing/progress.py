"""Word history excludes generated diary markers. Writing goals count the full note."""

from datetime import UTC
import re

from sqlalchemy import bindparam, select, update

from app.core.types import now
from app.infrastructure.schema import events
from app.modules import features
from app.modules.notes.document_parser import Markdown, count_parts
from app.modules.tasks.dates import Clock
from .schema import goals

MARKER = re.compile(r"(?m)^(?:## )?\[(?:快速捕捉|速记)\]\(#(?:day|capture)-[\da-f-]+\)\s*$")


_CHANGED = select(events.c.action).where(
    events.c.library_id == bindparam("lid"), events.c.entity_type == "recording",
    events.c.occurred_at > bindparam("stamp"),
    events.c.action.in_(bindparam("actions", expanding=True)),
)
_ACHIEVE = update(goals).where(goals.c.id == bindparam("gid")).values(achieved=bindparam("today"))


def word_count(markdown):
    return Markdown(markdown).words


def record(tx, ident, before, after, *, edited_at=None, active=True, before_parts=None, check_goal=False):
    if before == after.source:
        return
    keys = (*features.RECORDING, "writing_enabled") if check_goal else features.RECORDING
    flags = features.local(tx.conn, tx.library, *keys)
    enabled = {key for key in features.RECORDING if flags[key] is True}
    if enabled:
        stamp = now()
        if edited_at is not None:
            stamp = min(stamp, edited_at.astimezone(UTC).replace(tzinfo=None))
            # Never backfill offline edits that predate the latest opt-in.
            enabled.difference_update(tx.conn.scalars(_CHANGED, dict(
                lid=tx.lid, stamp=stamp, actions=tuple(enabled)
            )))
        delta = {}
        if active and "activity_history_enabled" in enabled:
            delta["active"] = True
        if "word_history_enabled" in enabled:
            prior = MARKER.sub("", before)
            before_words = (count_parts(before_parts) if before_parts is not None and prior == before
                            else word_count(prior))
            visible = MARKER.sub("", after.source)
            net = (after.words if visible == after.source else word_count(visible)) - before_words
            if net:
                delta["net"] = net
        if delta:
            tx.event("writing", ident, "edit", None, None, delta=delta, at=stamp)
    if flags.get("writing_enabled"):
        achieve(tx, ident, after)


_LATEST = select(goals).where(
    goals.c.library_id == bindparam("lid"), goals.c.note_id == bindparam("nid")
).order_by(goals.c.created_at.desc(), goals.c.id.desc()).limit(1)


def latest(conn, lid, nid):
    return conn.execute(_LATEST, dict(lid=lid, nid=nid)).mappings().first()


def achieve(tx, nid, text):
    """Both edits and goal creation already checked writing under the library lock."""
    goal = latest(tx.conn, tx.lid, nid)
    if goal and not goal["achieved"] and text.words >= goal["target"]:
        tx.conn.execute(_ACHIEVE, dict(gid=goal["id"], today=Clock.read(tx.conn, tx.library).today))
