"""领域和项目的写入口，任务和笔记仍通过各自服务写入。"""

from sqlalchemy import select, update, delete
from app.core.errors import require
from app.core.types import uid, now, name_parts
from app.modules.notes import service as note_service
from app.modules.notes.routes import New as NewNote
from app.modules.tasks import service as task_service
from app.modules.tasks.routes import New as NewTask
from app.modules.tasks.schema import tasks, task_links
from app.modules.ai.knowledge_cards import get as card
from app.modules.resources.schema import clips, outcomes
from . import relations as edges, properties
from .schema import areas, projects, project_links as links, values

CLOSED = ("Done", "Cancelled")


def existing(tx, kind, id):
    if kind == "note":
        return note_service.get(tx.conn, tx.lid, id)
    if kind == "card":
        c = card(tx, id)
        require(c["kind"] == "project", "NOT_FOUND", "Not a project card", 404)
        return c
    if kind == "task":
        t = task_service.find(tx.conn, tx.lid, id)
        require(
            not t["trashed_at"] and not t["promoted_project_id"], "INACTIVE_TASK", "Inactive task"
        )
        return t
    if kind in ("project", "area"):
        return edges.subject(tx, kind, id)
    table = clips if kind == "clip" else outcomes
    obj = (
        tx.conn.execute(select(table).where(table.c.library_id == tx.lid, table.c.id == id))
        .mappings()
        .first()
    )
    require(obj, "NOT_FOUND", "Material unavailable", 404)
    return obj


def schedule(start, end):
    require(
        all(not d or 1000 <= d.year < 9999 for d in [start, end])
        and (not start or not end or end >= start),
        "DATE_CONFLICT",
        "Check dates",
        422,
    )


def details(tx, cmd):
    title = name_parts(cmd.title, 512)[0]
    info = dict(
        title=title, description=cmd.description, next_step=cmd.next_step, end_date=cmd.end_date
    )
    if cmd.owner_type == "area":
        schedule(None, cmd.end_date)
        active = select(areas.c.title).where(
            areas.c.library_id == tx.lid, areas.c.status != "Archived", areas.c.id != cmd.id
        )
        require(
            all(t.casefold() != title.casefold() for t in tx.conn.scalars(active)),
            "NAME_CONFLICT",
            "Area name already used",
        )
    else:
        schedule(cmd.start_date, cmd.end_date)
        if cmd.parent_id:
            parent = existing(tx, "project", cmd.parent_id)
            require(parent["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen parent first")
            edges.acyclic(
                cmd.id,
                cmd.parent_id,
                tx.conn.execute(
                    select(projects.c.id, projects.c.parent_id).where(
                        projects.c.library_id == tx.lid
                    )
                ),
            )
        info.update(start_date=cmd.start_date, parent_id=cmd.parent_id)
    return info


def create(tx, cmd):
    require(not cmd.id, "INVALID_INPUT", "Do not supply an ID", 422)
    id = uid()
    info = details(tx, cmd)
    table = projects if cmd.owner_type == "project" else areas
    if cmd.owner_type == "project":
        info.update(milestones=[])
        if cmd.area_id:
            existing(tx, "area", cmd.area_id)
            edges.attach(tx, "area", cmd.area_id, "project", id)
            edges.modify(tx, "area", existing(tx, "area", cmd.area_id), "link")
        if cmd.card_id:
            existing(tx, "card", cmd.card_id)
            edges.attach(tx, "project", id, "card", cmd.card_id)
    tx.conn.execute(
        table.insert().values(
            **info, id=id, library_id=tx.lid, status="Doing", revision=1, updated_at=now()
        )
    )
    tx.event(cmd.owner_type, id, "create", None, 1)
    tx.change(cmd.owner_type, id, 1)
    if cmd.owner_type == "project":
        edges.notify_project(tx, id)
    return id


def close_check(tx, project):
    pid = project["id"]
    direct = select(links.c.target_id).where(
        links.c.library_id == tx.lid,
        links.c.kind == "task",
        links.c.owner_type == "project",
        links.c.owner_id == pid,
        links.c.role == "member",
    )
    active = select(tasks.c.id).where(
        tasks.c.library_id == tx.lid,
        tasks.c.id.in_(direct),
        tasks.c.cancelled_at.is_(None),
        tasks.c.completed_at.is_(None),
        tasks.c.trashed_at.is_(None),
        tasks.c.promoted_project_id.is_(None),
    )
    children = select(projects.c.id).where(
        projects.c.library_id == tx.lid,
        projects.c.parent_id == pid,
        projects.c.status.not_in(CLOSED),
    )
    require(
        not tx.conn.scalar(active.limit(1))
        and not tx.conn.scalar(children.limit(1))
        and all(m["done"] for m in project["milestones"]),
        "OPEN_MEMBERS",
        "Resolve outstanding work",
    )


def upgrade(tx, cmd):
    old = existing(tx, "task", cmd.id)
    require(
        not old["completed_at"] and not old["cancelled_at"], "INACTIVE_TASK", "Reopen task first"
    )
    tid = old["id"]
    children = list(
        tx.conn.scalars(
            select(tasks.c.id).where(
                tasks.c.id.in_(edges.children(tx, tid)),
                tasks.c.library_id == tx.lid,
                tasks.c.completed_at.is_(None),
                tasks.c.cancelled_at.is_(None),
                tasks.c.trashed_at.is_(None),
                tasks.c.promoted_project_id.is_(None),
            )
        )
    )
    require(
        set(children) == cmd.child_actions.keys(),
        "OPEN_CHILDREN",
        "Choose an action for each child",
    )
    pid = create(
        tx,
        cmd.model_copy(
            update={
                "id": None,
                "owner_type": "project",
                "title": old["title"],
                "description": old["description"],
                "next_step": old["next_step"] or "",
            }
        ),
    )
    history = {"task_id": tid, "children": {}}
    for child in children:
        chosen = cmd.child_actions[child]
        prev = edges.primary(tx, child)
        edges.relate(tx, child, tid, "parent", True)
        if chosen == "move":
            edges.attach(tx, "project", pid, "task", child, transfer=True)
        history["children"][child] = {
            "previous": prev,
            "move": chosen == "move",
            "revision": task_service.find(tx.conn, tx.lid, child)["revision"],
        }
    for nid in tx.conn.scalars(
        select(task_links.c.note_id).where(
            task_links.c.task_id == tid, task_links.c.is_broken.is_(False)
        )
    ):
        edges.attach(tx, "project", pid, "note", nid)
    tx.conn.execute(update(projects).where(projects.c.id == pid).values(origin=history))
    edges.bump_task(tx, old, "promote", promoted_project_id=pid)
    return pid


def undo(tx, project, keep):
    pid = project["id"]
    source = project["origin"]
    require(source, "NOT_FOUND", "No active promotion", 404)
    tid = source["task_id"]
    old = task_service.find(tx.conn, tx.lid, tid)
    require(old["promoted_project_id"] == pid, "PROMOTION_CHANGED", "Task changed")
    if keep:
        edges.modify(tx, "project", project, "detach_origin", origin=None)
    else:
        require(
            project["revision"] == 1
            and not tx.conn.scalar(
                select(projects.c.id).where(projects.c.parent_id == pid).limit(1)
            )
            and not tx.conn.scalar(
                select(links.c.owner_id)
                .where(links.c.kind == "project", links.c.target_id == pid)
                .limit(1)
            )
            and not tx.conn.scalar(
                select(values.c.target_id).where(values.c.target_id == pid).limit(1)
            )
            and not tx.conn.scalar(
                select(outcomes.c.id).where(outcomes.c.project_id == pid).limit(1)
            ),
            "PROMOTION_CHANGED",
            "Keep the edited project",
        )
        for child, entry in source["children"].items():
            row = task_service.find(tx.conn, tx.lid, child)
            require(
                row["revision"] == entry["revision"]
                and edges.primary(tx, child) == (pid if entry["move"] else entry["previous"]),
                "PROMOTION_CHANGED",
                "Child task changed",
            )
            if entry["move"] and entry["previous"]:
                dest = existing(tx, "project", entry["previous"])
                require(dest["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen previous project")
                edges.attach(tx, "project", entry["previous"], "task", child, transfer=True)
                edges.modify(tx, "project", dest, "restore_child")
        tx.conn.execute(delete(links).where(links.c.owner_id == pid))
        tx.conn.execute(delete(projects).where(projects.c.id == pid))
        tx.change("project", pid, 0, "delete")
        tx.event("project", pid, "undo_promotion", 1, None)
    edges.bump_task(tx, old, "restore_task", promoted_project_id=None)
    if not keep:
        for child in source["children"]:
            edges.relate(tx, child, tid, "parent", False)
    return tid


def execute(tx, cmd, enabled):
    kind, id, action = cmd.owner_type, cmd.id, cmd.action
    base = dict(operation_id=tx.operation_id, library_id=tx.lid, library_epoch=tx.epoch)
    if action == "relation":
        target = cmd.target_id
        if not target and cmd.relation == "parent" and not cmd.remove:
            target = task_service.save(tx, NewTask(**base, title=cmd.title))["id"]
            if enabled and (pid := edges.primary(tx, id)):
                require(
                    existing(tx, "project", pid)["status"] not in CLOSED,
                    "CLOSED_PROJECT",
                    "Reopen project",
                )
                edges.attach(tx, "project", pid, "task", target)
                edges.modify(tx, "project", existing(tx, "project", pid), "add_child")
        a, b = (target, id) if cmd.relation == "parent" else (id, target)
        edges.relate(tx, a, b, cmd.relation, cmd.remove)
        return {"id": target}
    if action == "complete":
        old = existing(tx, "task", id)
        task_service.transition(
            tx, old, "reopen" if old["completed_at"] else "complete", cmd.reason
        )
        return {"id": id}
    require(enabled, "FEATURE_DISABLED", "Projects disabled", 403)
    if action == "create":
        return {"id": create(tx, cmd)}
    if action == "upgrade":
        return {"id": upgrade(tx, cmd)}
    if action in ("field", "value"):
        if action == "value":
            existing(tx, cmd.kind, cmd.target_id)
        return properties.apply(tx, cmd)
    old = existing(tx, kind, id)
    if action == "undo" and kind == "project":
        return {"id": undo(tx, old, cmd.keep)}
    if action == "status":
        allowed = (
            ("Doing", "Archived")
            if kind == "area"
            else ("Doing", "Todo", "Paused", "Done", "Cancelled")
        )
        require(cmd.status in allowed, "INVALID_INPUT", "Check status", 422)
        fields = {"status": cmd.status}
        if kind == "project":
            require(cmd.status != old["status"], "INVALID_INPUT", "Status unchanged", 422)
            if cmd.status == "Done":
                close_check(tx, old)
            fields["completed_at"] = now() if cmd.status == "Done" else None
        elif cmd.status == "Doing":
            details(tx, cmd.model_copy(update={"title": old["title"]}))
        edges.modify(tx, kind, old, action, **fields)
        return {"id": id}
    require(
        old["status"] not in (*CLOSED, "Archived") or action == "edit",
        "CLOSED_PROJECT",
        "Reopen first",
    )
    target = cmd.target_id
    if action == "edit":
        fields = details(tx, cmd)
    elif action == "milestone" and kind == "project":
        stages = list(old["milestones"])
        if target:
            item = next((m for m in stages if m["id"] == target), None)
            require(item, "NOT_FOUND", "Milestone unavailable", 404)
            item["done"] = not item["done"]
        else:
            stages.append(
                dict(
                    id=uid(),
                    title=name_parts(cmd.title)[0],
                    done=False,
                    date=str(cmd.end_date) if cmd.end_date else None,
                )
            )
        fields = {"milestones": stages}
    else:
        require(
            action == "link" and cmd.kind != "area" and (kind == "area" or cmd.kind != "project"),
            "INVALID_INPUT",
            "Invalid link",
            422,
        )
        if not target and cmd.kind in ("task", "note") and not cmd.remove:
            target = (
                task_service.save(tx, NewTask(**base, title=cmd.title))
                if cmd.kind == "task"
                else note_service.create(tx, NewNote(**base, title=name_parts(cmd.title, 512)[0]))
            )["id"]
        require(target, "INVALID_INPUT", "Choose a target", 422)
        if not cmd.remove:
            existing(tx, cmd.kind, target)
        edges.attach(tx, kind, id, cmd.kind, target, cmd.role, cmd.remove, cmd.transfer)
        fields = {}
    edges.modify(tx, kind, old, action, **fields)
    return {"id": id, "target_id": target}
