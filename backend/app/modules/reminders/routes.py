from datetime import timedelta
from typing import Literal
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update, delete

from app.core.types import Command, Expected, now, iso
from app.core.errors import require
from app.infrastructure.edit import proof, check
from app.infrastructure.uow import transact
from app.main import response, respond
from app.modules.projects.schema import projects
from app.modules.projects.relations import modify, project_hooks
from app.modules.tasks.schema import tasks
from app.modules.tasks.dates import local
from . import service
from .schema import reminders as r

project_hooks.append(service.sync_project)


class Resolve(Command):
    action: Literal["claim", "ignore", "snooze"]
    device: str | None = Field(default=None, min_length=1, max_length=64)


class SetProject(Expected):
    reminders: list[service.Rule] = Field(max_length=12)


def project_data(db, conn, library, key):
    require(
        service.allowed(conn, library, "project"),
        "FEATURE_DISABLED",
        "Enable project reminders",
        403,
    )
    row = (
        conn.execute(
            select(projects).where(projects.c.library_id == library["id"], projects.c.id == key)
        )
        .mappings()
        .first()
    )
    require(service.active(row), "NOT_FOUND", "Active project not found", 404)
    rules = service.fields(service.rows(conn, library, "project", [key])[key])
    return row, dict(
        **rules,
        title=row["title"],
        start_at=str(row["start_date"] or ""),
        end_at=str(row["end_date"] or ""),
        **proof(db, conn, library, "project-reminders", row, rules),
    )


def register(app):
    db = app.state.db

    @app.get("/api/v1/reminders/projects/{key}")
    def read_project(key: str, request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            return response(request, project_data(db, c, db.identity(c), key)[1])

    @app.put("/api/v1/reminders/projects/{key}")
    def save_project(key: str, cmd: SetProject, request: Request):
        def execute(tx):
            row, data = project_data(db, tx.conn, tx.library, key)
            check(cmd, data, cmd.expected_revision)
            service.sync(tx, "project", row, cmd.reminders, data["reminder_ids"])
            modify(tx, "project", row, "reminders")
            return {"id": key}

        return respond(request, transact(db, cmd, "PUT /reminders/projects/" + key, execute))

    @app.get("/api/v1/reminders")
    def pending(request: Request):
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            lib = db.identity(c)
            stamp = now()
            items = []
            for kind, table in [("task", tasks), ("project", projects)]:
                if not service.allowed(c, lib, kind):
                    continue
                query = (
                    select(table, r.c.id.label("rid"), r.c.due_at)
                    .join(r, table.c.id == r.c.entity_id)
                    .where(
                        service.scope(lib),
                        r.c.entity_type == kind,
                        table.c.library_id == lib["id"],
                        r.c.due_at <= stamp,
                    )
                )
                for row in c.execute(query).mappings():
                    if service.active(row):
                        items.append(
                            dict(
                                id=row["rid"],
                                entity_type=kind,
                                entity_id=row["id"],
                                revision=str(row["revision"]),
                                title=row["title"],
                                due_at=iso(row["due_at"]),
                                missed=stamp - row["due_at"] >= timedelta(minutes=1),
                            )
                        )
            return response(
                request,
                dict(
                    library_id=lib["id"],
                    library_epoch=lib["epoch"],
                    items=sorted(items, key=lambda i: i["due_at"], reverse=True),
                ),
            )

    @app.post("/api/v1/reminders/{key}")
    def resolve(key: str, cmd: Resolve, request: Request):
        def execute(tx):
            instance = (
                tx.conn.execute(select(r).where(service.scope(tx.library), r.c.id == key))
                .mappings()
                .first()
            )
            if not instance:
                return {"claimed": False}
            kind, target = instance["entity_type"], instance["entity_id"]
            table = projects if kind == "project" else tasks
            row = (
                tx.conn.execute(
                    select(table).where(table.c.library_id == tx.lid, table.c.id == target)
                )
                .mappings()
                .first()
            )
            stamp = now()
            require(
                service.allowed(tx.conn, tx.library, kind)
                and service.active(row)
                and stamp >= instance["due_at"],
                "REMINDER_STALE",
                "Refresh reminders",
            )
            if cmd.action == "claim":
                devices = instance["devices"]
                if (
                    not cmd.device
                    or cmd.device in devices
                    or stamp - instance["due_at"] >= timedelta(minutes=1)
                ):
                    return {"claimed": False}
                tx.conn.execute(
                    update(r).where(r.c.id == key).values(devices=[*devices, cmd.device])
                )
                return {"claimed": True}
            tx.conn.execute(delete(r).where(r.c.id == key))
            if cmd.action == "snooze":
                future = (stamp + timedelta(minutes=10)).replace(second=0, microsecond=0)
                at = local(future, tx.library["timezone"]).isoformat(timespec="minutes")
                existing = service.fields(service.rows(tx.conn, tx.library, kind, [target])[target])
                rules = [service.Rule(**v) for v in existing["reminders"]]
                rules.append(service.Rule(anchor="fixed", at=at))
                service.sync(tx, kind, row, rules, existing["reminder_ids"])
            tx.event("reminder", key, cmd.action, None, None, delta={"entity_id": target})
            return {"id": key}

        return respond(request, transact(db, cmd, "POST /reminders/" + key, execute))
