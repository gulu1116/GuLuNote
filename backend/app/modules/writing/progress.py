"""Word history excludes generated diary markers. Writing goals count the full note."""

from datetime import UTC
import re

from sqlalchemy import select, update

from app.core.types import now
from app.infrastructure.schema import events, settings
from app.modules import features
from app.modules.notes.document_parser import Markdown, count_parts
from app.modules.tasks.dates import Clock
from .schema import goals

MARKER = re.compile(r"(?m)^(?:## )?\[(?:快速捕捉|速记)\]\(#(?:day|capture)-[\da-f-]+\)\s*$")


def word_count(markdown):
    return Markdown(markdown).words


def record(tx, ident, before, after, *, edited_at=None, active=True, before_parts=None):
    if before == after.source:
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
        prior = MARKER.sub("", before)
        before_words = (count_parts(before_parts) if before_parts is not None and prior == before
                        else word_count(prior))
        visible = MARKER.sub("", after.source)
        net = (after.words if visible == after.source else word_count(visible)) - before_words
        if net:
            delta["net"] = net
    if delta:
        tx.event("writing", ident, "edit", None, None, delta=delta, at=stamp)


def latest(conn, lid, nid):
    return (
        conn.execute(
            select(goals)
            .where(goals.c.library_id == lid, goals.c.note_id == nid)
            .order_by(goals.c.created_at.desc(), goals.c.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )


def achieve(tx, nid, text):
    goal = latest(tx.conn, tx.lid, nid)
    if (
        goal
        and not goal["achieved"]
        and features.setting(tx.conn, tx.library, "writing_enabled")
        and text.words >= goal["target"]
    ):
        tx.conn.execute(
            update(goals)
            .where(goals.c.id == goal["id"])
            .values(achieved=Clock.read(tx.conn, tx.library).today)
        )
