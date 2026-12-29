"""领域和项目的写入口，任务和笔记仍通过各自服务写入。"""

from sqlalchemy import delete, exists, select, update
from app.core.errors import require
from app.infrastructure.schema import id_key
from app.core.types import uid, now, name_parts
from app.modules.notes import service as note_service
from app.modules.notes.commands import NoteDraft
from app.modules.tasks import service as task_service
from app.modules.tasks.commands import TaskDraft
from app.modules.tasks.read import OPEN_TASK, find, require_task
from app.modules.tasks.schema import tasks, task_links
from app.modules.ai.knowledge_cards import get as card
from app.modules.ai.schema import knowledge_cards as cards
from app.modules.resources.schema import clips, outcomes
from . import relations as edges, properties
from .commands import ProjectChange
from .schema import areas, projects, project_links as links, relations, values

CLOSED = ("Done", "Cancelled")


def require_target(tx, kind, id):
    if kind == "note":
        note_service.require_notes(tx.conn, tx.lid, id)
    elif kind == "card":
        row = card(tx, id, cards.c.kind)
        require(row["kind"] == "project", "NOT_FOUND", "Not a project card", 404)
    elif kind == "task":
        row = find(tx.conn, tx.lid, id, tasks.c.trashed_at, tasks.c.promoted_project_id)
        edges.require_active(row)
    elif kind in ("project", "area"):
        edges.subject(tx, kind, id, "id")
    else:
        table = clips if kind == "clip" else outcomes
        query = select(table.c.id).where(table.c.library_id == tx.lid, table.c.id == id)
        obj = tx.conn.scalar(query)
        require(obj is not None, "NOT_FOUND", "Material unavailable", 404)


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
            parent = edges.subject(tx, "project", cmd.parent_id, "status")
            require(parent["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen parent first")
            if cmd.id:
                pairs = select(projects.c.id, projects.c.parent_id).where(
                    projects.c.library_id == tx.lid, projects.c.parent_id.is_not(None)
                )
                _, ancestors = edges.ancestry(cmd.parent_id, tx.conn.execute(pairs))
                edges.acyclic(cmd.id, ancestors)
        info.update(start_date=cmd.start_date, parent_id=cmd.parent_id)
    return info


def create(tx, cmd: ProjectChange):
    require(not cmd.id, "INVALID_INPUT", "Do not supply an ID", 422)
    id = uid()
    info = details(tx, cmd)
    table = projects if cmd.owner_type == "project" else areas
    if cmd.owner_type == "project":
        info.update(milestones=[])
        if cmd.area_id:
            area = edges.subject(tx, "area", cmd.area_id)
            edges.attach(tx, "area", cmd.area_id, "project", id)
            edges.modify(tx, "area", area, "link")
        if cmd.card_id:
            require_target(tx, "card", cmd.card_id)
            edges.attach(tx, "project", id, "card", cmd.card_id)
    tx.conn.execute(
        table.insert().values(
            **info, id=id, library_id=tx.lid, status="Doing", revision=1, updated_at=now()
        )
    )
    tx.event(cmd.owner_type, id, "create", None, 1)
    tx.change(cmd.owner_type, id, 1)
    return id


def close_check(tx, project):
    pid = project["id"]
    direct = select(links.c.target_id).where(edges.task_members(tx.lid), links.c.owner_id == pid)
    active = select(tasks.c.id).where(tasks.c.library_id == tx.lid, tasks.c.id.in_(direct), OPEN_TASK)
    children = select(projects.c.id).where(
        projects.c.library_id == tx.lid,
        projects.c.parent_id == pid,
        projects.c.status.not_in(CLOSED),
    )
    require(
        not tx.conn.scalar(select(active.exists() | children.exists()))
        and all(m["done"] for m in project["milestones"]),
        "OPEN_MEMBERS",
        "Resolve outstanding work",
    )


def upgrade(tx, cmd):
    old = edges.require_active(find(tx.conn, tx.lid, cmd.id))
    require(
        not old["completed_at"] and not old["cancelled_at"], "INACTIVE_TASK", "Reopen task first"
    )
    tid = old["id"]
    children = edges.task_owners(tx, edges.open_children(tx, tid))
    require(
        children.keys() == cmd.child_actions.keys(),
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
    if children:
        tx.conn.execute(delete(relations).where(
            relations.c.library_id == tx.lid, relations.c.target_id == tid,
            relations.c.kind == "parent", relations.c.task_id.in_(children),
        ))
    for child, row in children.items():
        move = cmd.child_actions[child] == "move"
        rev = edges.bump_task(tx, row, "unlink_parent")
        if move:
            edges.attach(tx, "project", pid, "task", child, transfer=True, previous=row["owner"])
        history["children"][child] = dict(previous=row["owner"], move=move, revision=rev)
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
    old = find(tx.conn, tx.lid, tid)
    require(old["promoted_project_id"] == pid, "PROMOTION_CHANGED", "Task changed")
    if keep:
        edges.modify(tx, "project", project, "detach_origin", origin=None)
    else:
        require(
            project["revision"] == 1
            and not tx.conn.scalar(select(
                exists().where(projects.c.parent_id == pid)
                | exists().where(links.c.kind == "project", links.c.target_id == pid)
                | exists().where(values.c.target_id == pid)
                | exists().where(outcomes.c.project_id == pid)
            )),
            "PROMOTION_CHANGED",
            "Keep the edited project",
        )
        children = source["children"]
        query = select(tasks.c.id, tasks.c.trashed_at, tasks.c.promoted_project_id).where(
            tasks.c.library_id == tx.lid, tasks.c.id.in_(children)
        )
        rows = edges.task_owners(tx, query) if children else {}
        for child, entry in children.items():
            row = require_task(rows.get(id_key(child)))
            require(
                row["revision"] == entry["revision"]
                and row["owner"] == (pid if entry["move"] else entry["previous"]),
                "PROMOTION_CHANGED",
                "Child task changed",
            )
            if entry["move"] and entry["previous"]:
                dest = edges.subject(tx, "project", entry["previous"])
                require(dest["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen previous project")
                edges.attach(tx, "project", entry["previous"], "task", child, transfer=True, previous=pid)
                edges.modify(tx, "project", dest, "restore_child")
        tx.conn.execute(delete(links).where(links.c.owner_id == pid))
        tx.conn.execute(delete(projects).where(projects.c.id == pid))
        tx.change("project", pid, 0, "delete")
        tx.event("project", pid, "undo_promotion", 1, None)
    edges.bump_task(tx, old, "restore_task", promoted_project_id=None)
    if not keep:
        sources = ((child, rows[id_key(child)]) for child in children)
        edges.connect(tx, sources, tid, dict(old, promoted_project_id=None), "parent")
    return tid


def execute(tx, cmd, enabled):
    kind, id, action = cmd.owner_type, cmd.id, cmd.action
    if action == "relation":
        target = cmd.target_id
        if not target and cmd.relation == "parent" and not cmd.remove:
            target = task_service.save(tx, TaskDraft(title=cmd.title))["id"]
            if enabled and (pid := tx.conn.scalar(edges.primary(tx, id))):
                project = edges.subject(tx, "project", pid)
                require(project["status"] not in CLOSED, "CLOSED_PROJECT", "Reopen project")
                edges.attach(tx, "project", pid, "task", target)
                edges.modify(tx, "project", project, "add_child")
        a, b = (target, id) if cmd.relation == "parent" else (id, target)
        edges.relate(tx, a, b, cmd.relation, cmd.remove)
        return {"id": target}
    if action == "complete":
        old = edges.require_active(find(tx.conn, tx.lid, id))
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
            require_target(tx, cmd.kind, cmd.target_id)
        return properties.apply(tx, cmd)
    old = edges.subject(tx, kind, id)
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
                task_service.save(tx, TaskDraft(title=cmd.title))
                if cmd.kind == "task"
                else note_service.create(tx, NoteDraft(title=name_parts(cmd.title, 512)[0]))
            )["id"]
        else:
            require(target, "INVALID_INPUT", "Choose a target", 422)
            if not cmd.remove:
                require_target(tx, cmd.kind, target)
        edges.attach(tx, kind, id, cmd.kind, target, cmd.role, cmd.remove, cmd.transfer)
        fields = {}
    edges.modify(tx, kind, old, action, **fields)
    return {"id": id, "target_id": target}
