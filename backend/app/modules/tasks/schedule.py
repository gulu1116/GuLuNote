"""排期变更与预览使用同一份规范化结果。"""

from datetime import date
from hmac import compare_digest

from sqlalchemy import select

from app.core.errors import require
from app.infrastructure.edit import proof
from app.infrastructure.schema import events
from . import dates


def event(tx, old, event_id):
    row = (
        tx.conn.execute(
            select(events).where(
                events.c.library_id == tx.lid,
                events.c.entity_type == "task",
                events.c.entity_id == old["id"],
                events.c.id == event_id,
            )
        )
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "Unknown task event", 404)
    return row


def prepare(tx, old, fields, *, archive=False, restore=None):
    clock = dates.Clock.read(tx.conn, tx.library)
    updates = dates.apply_endpoints(old, fields, clock.timezone)
    for key in ("plan_kind", "plan_start"):
        if key in fields:
            updates[key] = fields[key]
    require(not (archive and restore), "INVALID_INPUT", "Choose one intent", 422)
    if old["plan_kind"] == "day" and fields.get("start_at"):
        require(archive, "PREVIEW_REQUIRED", "Review original day plan")
    if archive:
        require(
            old["plan_kind"] == "day"
            and fields.get("start_at")
            and not fields.get("plan_start")
            and fields.get("plan_kind", "none") == "none",
            "INVALID_INPUT",
            "Check previous day",
            422,
        )
        updates.update(plan_kind="none", plan_start=None)
    if restore:
        original = event(tx, old, restore)["delta"].get("archived_day_a")
        require(
            original
            and old["plan_kind"] == "none"
            and not fields.get("start_at")
            and not {"plan_kind", "plan_start"}.intersection(fields),
            "INVALID_INPUT",
            "Cannot restore over a plan",
            422,
        )
        updates.update(plan_kind="day", plan_start=date.fromisoformat(original["plan_start"]))
    new = {**old, **updates}
    dates.validate(new, clock.timezone)
    prior_start, _ = dates.bounds(old, clock.timezone)
    start, end = dates.bounds(new, clock.timezone)
    clears_future = bool(
        prior_start
        and not start
        and end
        and (prior_start > end or prior_start == end and new.get("due_date"))
    )
    return updates, bool(archive or restore or clears_future), clock


def preview(db, tx, old, cmd, *, confirm=False):
    fields = cmd.fields.model_dump(exclude_unset=True)
    updates, required, clock = prepare(
        tx, old, fields, archive=cmd.archive_day_a, restore=cmd.restore_day_a_event_id
    )
    if confirm and not required and not cmd.preview_token:
        return updates
    after = dict(old, **updates)
    before, proposed = dates.stamp(old), dates.stamp(after)
    state = dict(
        before=before,
        after=proposed,
        timezone=clock.timezone,
        token=cmd.edit_token,
        fields=cmd.fields.model_dump(mode="json", exclude_unset=True),
        archive=cmd.archive_day_a,
        restore=cmd.restore_day_a_event_id,
        add=cmd.add_note_ids,
        remove=cmd.remove_note_ids,
    )
    signed = proof(db, tx.conn, tx.library, "task-schedule", old, state)["edit_token"]
    if confirm:
        require(
            cmd.preview_token and compare_digest(signed.encode(), cmd.preview_token.encode()),
            "PREVIEW_REQUIRED",
            "Review the changed schedule",
        )
        return updates
    return dict(
        before=before,
        after=proposed,
        preview_token=signed,
        conflict=dates.facts(after, clock)["conflict"],
        required=required,
    )
