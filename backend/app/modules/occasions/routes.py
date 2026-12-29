"""按库日计算本次纪念，只有用户点击才建立日程。"""

from datetime import date
from typing import Literal
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import Command, Expected, uid, name_parts, now
from app.infrastructure.edit import proof_factory, check
from app.http import response, write_command
from app.modules import features
from app.modules.tasks import dates, service
from app.modules.tasks.read import find
from app.modules.tasks.commands import TaskDraft
from app.modules.tasks.schema import tasks
from app.modules.reminders import service as reminders
from .schema import occasions as o
from . import handoff
from .dates import occurrence


class Occasion(Command):
    title: str = Field(min_length=1, max_length=512)
    target_date: date
    mode: Literal["until", "since"] = "until"
    recurrence: Literal["once", "yearly", "leap_only"] = "once"


class Edit(Occasion, Expected):
    state: Literal["active", "archived", "trash"] = "active"
    pinned: bool = False
    sync: bool = False


class Schedule(Expected):
    day: date
    clock: str = Field("09:00", pattern="^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    offsets: list[Literal[0, 1, 2, 3, 7]] = Field(default_factory=list, max_length=5)


def info(cmd):
    require(1000 <= cmd.target_date.year < 9999, "INVALID_INPUT", "Check date", 422)
    return dict(
        title=name_parts(cmd.title, 512)[0],
        target_date=cmd.target_date,
        mode=cmd.mode,
        recurrence=cmd.recurrence,
    )


def permit(conn, lib):
    options = features.local(conn, lib, "occasions_enabled", "reminders_enabled", "timezone")
    require(options["occasions_enabled"], "FEATURE_DISABLED", "Dates disabled", 403)
    return options


def signed(sign, row):
    return sign(
        "occasion",
        row,
        [
            row["title"],
            str(row["target_date"]),
            row["mode"],
            row["state"],
            row["pinned"],
            row["recurrence"],
            row["bindings"],
        ],
    )


def original(db, tx, id, cmd):
    options = permit(tx.conn, tx.library)
    old = (
        tx.conn.execute(select(o).where(o.c.id == id, o.c.library_id == tx.lid)).mappings().first()
    )
    require(old, "NOT_FOUND", "Occasion unavailable", 404)
    check(cmd, signed(proof_factory(db, tx.conn, tx.library), old), cmd.expected_revision)
    return old, options


def revise(tx, old, action, **fields):
    revision = old["revision"] + 1
    id = old["id"]
    tx.conn.execute(
        update(o).where(o.c.id == id).values(**fields, revision=revision, updated_at=now())
    )
    tx.change("occasion", id, revision)
    tx.event("occasion", id, action, revision - 1, revision)
    return {"id": id}


def can_move(task, day, today):
    return bool(
        task
        and day >= today
        and reminders.active(task)
        and task["task_type"] == "schedule"
        and task["start_date"] == day
        and not task["due_date"]
        and not task["end_utc"]
        and task["plan_kind"] == "none"
    )


def edit(db, tx, id, cmd):
    old, options = original(db, tx, id, cmd)
    values = info(cmd)
    if cmd.sync:
        today = dates.Clock(options["timezone"]).today
        day = occurrence(old["target_date"], old["recurrence"], today)
        new = occurrence(cmd.target_date, cmd.recurrence, today)
        links = dict(old["bindings"])
        require(
            str(day) in links
            and str(new) not in links
            and new >= today
            and old["state"] == cmd.state == "active",
            "REVISION_CONFLICT",
            "Check linked schedule",
        )
        tid = links.pop(str(day))
        task = find(tx.conn, tx.lid, tid)
        require(can_move(task, day, today), "SCHEDULE_CHANGED", "Review the edited schedule")
        service.apply(
            tx, task, {**{k: task[k] for k in service.EDITABLE}, "start_date": new}, set(), set()
        )
        links[str(new)] = tid
        values["bindings"] = links
    return revise(tx, old, "edit", state=cmd.state, pinned=cmd.pinned, **values)


def rules(cmd, clock):
    valid = []
    missed = []
    for d in sorted(set(cmd.offsets)):
        rule = reminders.Rule(anchor="start", minutes=-1440 * d, clock=cmd.clock)
        if reminders.due(rule, {"start_date": cmd.day}, clock.timezone) <= clock.as_of:
            missed.append(d)
        else:
            valid.append(rule)
    return valid, missed


def schedule(db, tx, id, cmd):
    old, options = original(db, tx, id, cmd)
    clock = dates.Clock(options["timezone"])
    day = occurrence(old["target_date"], old["recurrence"], clock.today)
    require(old["state"] == "active" and day == cmd.day, "REVISION_CONFLICT", "Review occurrence")
    if existing := old["bindings"].get(str(day)):
        return {"task_id": existing, "existing": True}
    valid, missed = rules(cmd, clock)
    if cmd.offsets:
        require(options["reminders_enabled"], "FEATURE_DISABLED", "Reminders disabled", 403)
    task = service.save(
        tx,
        TaskDraft(
            title=old["title"],
            description=f"纪念日 · {old['title']} · {day}\n/tools/dates?item={id}",
            task_type="schedule",
            start_at=str(day),
            reminders=valid or None,
        ),
    )
    revise(tx, old, "schedule", bindings={**old["bindings"], str(day): task["id"]})
    return {"task_id": task["id"], "skipped": missed}


def register(app):
    db = app.state.db
    handoff.register(app)

    @app.get("/api/v1/occasions")
    def listing(request: Request):
        with db.snapshot() as c:
            lib = db.identity(c)
            options = permit(c, lib)
            clock = dates.Clock(options["timezone"])
            items = c.execute(select(o).where(o.c.library_id == lib["id"])).mappings().all()
            ids = {tid for row in items for tid in row["bindings"].values()}
            linked = {}
            if ids:
                query = select(
                    tasks.c.id, *reminders.active_fields(tasks), tasks.c.task_type,
                    tasks.c.start_date, tasks.c.due_date, tasks.c.end_utc, tasks.c.plan_kind,
                ).where(tasks.c.library_id == lib["id"], tasks.c.id.in_(ids))
                linked = {r["id"]: r for r in c.execute(query).mappings()}
            sign = proof_factory(db, c, lib) if items else None
            result = []
            for row in items:
                target = row["target_date"]
                day = occurrence(target, row["recurrence"], clock.today)
                entries = []
                for k, tid in sorted(row["bindings"].items(), reverse=True):
                    task = linked.get(tid)
                    entries.append(
                        dict(
                            id=tid,
                            day=k,
                            trashed=not task or bool(task["trashed_at"]),
                            moved=bool(task and str(task["start_date"]) != k),
                            can_sync=k == str(day) and can_move(task, day, clock.today),
                        )
                    )
                result.append(
                    {
                        **signed(sign, row),
                        **{k: row[k] for k in ("title", "mode", "recurrence", "state", "pinned")},
                        "target_date": str(target),
                        "day": str(day),
                        "days": (day - clock.today).days,
                        "elapsed": (clock.today - target).days,
                        "entries": entries,
                    }
                )
            return response(request, dict(
                items=result, reminders=options["reminders_enabled"], **clock.public()
            ))

    @app.post("/api/v1/occasions")
    def create(request: Request, cmd: Occasion):
        def execute(tx):
            permit(tx.conn, tx.library)
            id = uid()
            tx.conn.execute(
                o.insert().values(
                    **info(cmd),
                    id=id,
                    library_id=tx.lid,
                    state="active",
                    revision=1,
                    pinned=False,
                    bindings={},
                    updated_at=now(),
                )
            )
            tx.change("occasion", id, 1)
            tx.event("occasion", id, "create", None, 1)
            return {"id": id}

        return write_command(request, cmd, execute)

    @app.patch("/api/v1/occasions/{id}")
    def change(request: Request, id: str, cmd: Edit):
        return write_command(request, cmd, lambda tx: edit(db, tx, id, cmd))

    @app.post("/api/v1/occasions/{id}/schedule")
    def link(request: Request, id: str, cmd: Schedule):
        return write_command(request, cmd, lambda tx: schedule(db, tx, id, cmd))
