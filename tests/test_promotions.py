from datetime import datetime
from operator import itemgetter

import pytest
from sqlalchemy import insert, select, update

from app.core.types import uid
from app.infrastructure.schema import events
from app.modules.projects.schema import relations
from app.modules.reminders.schema import reminders
from app.modules.resources.schema import outcomes
from app.modules.tasks.schema import task_links
from api_client import post
from note_commands import submit_resource as submit
from project_commands import send, view


def membership_snapshot(client):
    """Compare every link and parent field by key, independent of the MySQL access plan."""
    data = view(client)
    data["links"].sort(key=itemgetter("owner_type", "owner_id", "kind", "target_id"))
    data["relations"].sort(key=itemgetter("task_id", "kind", "target_id"))
    return data


def test_promotion_restores_each_owner_child_revision_and_claimed_reminders(client, db, sql_calls):
    c = client
    first, second = [send(c, "create", title=title)["id"] for title in ("研究", "合著")]
    tid = send(c, "link", id=first, title="成书")["target_id"]
    children = [send(c, "relation", id=tid, title=f"章节{i}")["id"] for i in range(6)]
    for key in children[2:4]:
        send(c, "link", id=second, target_id=key, transfer=True)
    for key in children[4:]:
        send(c, "link", id=first, target_id=key, remove=True)
    send(c, "link", id=first, target_id=children[2], role="reference")
    previous = dict(zip(children, [first, first, second, second, None, None], strict=True))
    actions = {key: "move" if i in (0, 1, 2, 4) else "detach" for i, key in enumerate(children)}
    note, draft, broken = (
        post(c, "/notes", title=name).json()["data"]["id"] for name in ("摘录", "草稿", "历史")
    )
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        conn.execute(task_links.insert(), [
            dict(task_id=tid, note_id=key, is_broken=key == broken) for key in (note, draft, broken)])
        reminder = dict(
            id=uid(), library_id=lib["id"], epoch=lib["epoch"], entity_type="project",
            entity_id=first, due_at=datetime(2040, 3, 1, 12), devices=[{"device": uid()}],
            rules=[dict(anchor="fixed", minutes=0, at="2040-03-01T12:00+00:00")],
        )
        conn.execute(reminders.insert().values(**reminder))

    def revisions(snapshot, kind):
        return {r["id"]: r["revision"] for r in snapshot[kind]}

    before = membership_snapshot(c)
    old = revisions(before, "tasks")
    projects = revisions(before, "projects")
    op = dict(proof=before["proof"], op=uid(), id=tid, child_actions=actions)
    task = c.get("/api/v1/projects", params={"task_id": tid}).json()["data"]["task"]
    assert set(task["note_ids"]) == {note, draft}
    sql_calls.clear()
    pid = send(c, "upgrade", **op)["id"]
    copies = [q for q in sql_calls if "FROM task_note_links" in q]
    assert len(copies) == 1 and copies[0].startswith("INSERT INTO project_links")
    assert send(c, "upgrade", **op)["id"] == pid
    promoted = membership_snapshot(c)
    project = next(p for p in promoted["projects"] if p["id"] == pid)
    assert project["origin"] == {"task_id": tid, "children": {
        key: dict(previous=previous[key], move=mode == "move", revision=old[key] + 1)
        for key, mode in actions.items()
    }}
    assert {r["target_id"] for r in promoted["links"] if r["owner_id"] == pid} == {
        note, draft, *(k for k, mode in actions.items() if mode == "move")
    }
    assert revisions(promoted, "projects") == {first: projects[first] + 2, second: projects[second] + 1, pid: 1}

    send(c, "status", id=second, status="Cancelled")
    closed = membership_snapshot(c)
    send(c, "undo", id=pid, error="CLOSED_PROJECT")
    assert membership_snapshot(c) == closed
    send(c, "status", id=second, status="Doing")
    undo = dict(id=pid, proof=membership_snapshot(c)["proof"], op=uid())
    sql_calls.clear()
    assert send(c, "undo", **undo)["id"] == tid
    assert sum("FROM task_relations" in q for q in sql_calls) == 1
    assert sum("FROM tasks" in q for q in sql_calls) == 2
    assert send(c, "undo", **undo)["id"] == tid
    restored = membership_snapshot(c)
    assert restored["relations"] == before["relations"] and restored["links"] == before["links"]
    assert revisions(restored, "tasks") == {key: rev + 2 for key, rev in old.items()}
    assert revisions(restored, "projects") == {first: projects[first] + 4, second: projects[second] + 4}
    with db.engine.connect() as conn:
        assert conn.execute(select(reminders)).mappings().one() == reminder
        moves = conn.execute(select(events.c.action, events.c.after_revision).where(
            events.c.operation_id == undo["op"], events.c.entity_id == pid,
        )).all()
        assert set(moves) == {("transfer", 2), ("transfer", 3), ("transfer", 4), ("undo_promotion", None)}


def test_promotion_rejects_child_changes_and_retains_the_edited_project(client):
    tid = post(client, "/tasks", title="亲子关系").json()["data"]["id"]
    child = send(client, "relation", id=tid, title="下级")["id"]
    pid = send(client, "upgrade", id=tid, child_actions={child: "detach"})["id"]
    another = send(client, "create", title="新项目")["id"]
    send(client, "link", id=another, target_id=child)
    changed = membership_snapshot(client)
    send(client, "undo", id=pid, error="PROMOTION_CHANGED")
    assert membership_snapshot(client) == changed
    send(client, "link", id=another, target_id=child, remove=True)
    send(client, "complete", id=child)
    changed = membership_snapshot(client)
    send(client, "undo", id=pid, error="PROMOTION_CHANGED")
    assert membership_snapshot(client) == changed
    send(client, "undo", id=pid, keep=True)
    after = membership_snapshot(client)
    assert not after["relations"] and not any(project["origin"] for project in after["projects"])
    task = next(t for t in after["tasks"] if t["id"] == tid)
    assert not task["promoted_project_id"]


@pytest.mark.parametrize("dependency", ["area", "parent", "value", "outcome"])
def test_undo_checks_external_references_even_with_unchanged_project_revision(client, db, dependency):
    tid = post(client, "/tasks", title="进展").json()["data"]["id"]
    pid = send(client, "upgrade", id=tid)["id"]
    if dependency == "area":
        area = send(client, "create", title="活动", owner_type="area")["id"]
        send(client, "link", owner_type="area", id=area, kind="project", target_id=pid)
    elif dependency == "parent":
        send(client, "create", title="子项目", parent_id=pid)
    elif dependency == "value":
        field = send(client, "field", kind="project", title="合同号")["id"]
        send(client, "value", kind="project", target_id=pid, id=field, value="42")
    else:
        # Existing delivery associated with the promoted task and its project.
        result = submit(client, "outcomes", task_id=tid, title="结果", kind="text",
                        content="结项", delivered="2026-12-01")
        with db.engine.begin() as conn:
            conn.execute(update(outcomes).where(outcomes.c.id == result["id"]).values(project_id=pid))
    before = membership_snapshot(client)
    assert next(p["revision"] for p in before["projects"] if p["id"] == pid) == 1
    send(client, "undo", id=pid, error="PROMOTION_CHANGED")
    assert membership_snapshot(client) == before


@pytest.mark.parametrize("graph", ["cycle", "new_parent", "already_linked"])
def test_undo_checks_the_current_graph_and_keeps_unchanged_edges_idempotent(client, db, graph):
    tid = post(client, "/tasks", title="章节").json()["data"]["id"]
    children = [send(client, "relation", id=tid, title=f"分节{i}")["id"] for i in range(3)]
    pid = send(client, "upgrade", id=tid, child_actions=dict.fromkeys(children, "detach"))["id"]
    first, _, last = sorted(children)
    src, dest = {"cycle": (tid, last), "new_parent": (last, first),
                 "already_linked": (last, tid)}[graph]
    with db.engine.begin() as conn:
        conn.execute(insert(relations).values(
            library_id=db.identity(conn)["id"], task_id=src, kind="parent", target_id=dest))
    before = membership_snapshot(client)
    if graph != "already_linked":
        send(client, "undo", id=pid, error="CYCLE" if graph == "cycle" else "HAS_PARENT")
        assert membership_snapshot(client) == before
    else:
        send(client, "undo", id=pid)
        after = membership_snapshot(client)
        revisions = {r["id"]: r["revision"] for r in before["tasks"]}
        assert all(r["revision"] == revisions[r["id"]] + (r["id"] != last) for r in after["tasks"])
        assert {r["task_id"] for r in after["relations"]} == set(children)


def test_late_closed_owner_rolls_back_the_entire_transfer_then_undo_restores_membership(client, db, sql_calls):
    from sqlalchemy import func
    from app.infrastructure.schema import changes
    from app.modules.projects.schema import project_links
    from app.modules.tasks.schema import tasks

    c = client
    owner = send(c, "create", title="编校")["id"]
    tid = send(c, "link", id=owner, title="汇编")["target_id"]
    third = send(c, "create", title="审稿")["id"]
    keys = sorted(uid() for _ in range(35))
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        base = conn.execute(select(tasks).where(tasks.c.id == tid)).mappings().one()
        conn.execute(tasks.insert(), [
            dict(base, id=key, title=f"校对 {i}") for i, key in enumerate(keys)
        ])
        conn.execute(relations.insert(), [
            dict(task_id=key, target_id=tid, library_id=lid, kind="parent") for key in keys
        ])
        conn.execute(project_links.insert(), [
            dict(owner_type="project", owner_id=third if key == keys[-1] else owner, kind="task", library_id=lid,
                 target_id=key, role="member") for key in keys
        ])

    before = membership_snapshot(c)
    sql_calls.clear()
    pid = send(c, "upgrade", proof=before["proof"], id=tid, child_actions=dict.fromkeys(keys, "move"))["id"]
    assert sum("FROM projects" in q for q in sql_calls) == 1
    assert sum("FROM reminders" in q for q in sql_calls) == 2
    promoted = next(p for p in view(c)["projects"] if p["id"] == pid)
    last = list(promoted["origin"]["children"])[-1]
    assert last == keys[-1]
    send(c, "link", id=owner, target_id=keys[0], role="reference")
    send(c, "status", id=third, status="Cancelled")
    changed = membership_snapshot(c)
    op = uid()
    with db.engine.connect() as conn:
        seq = conn.scalar(select(func.max(changes.c.seq)))
    sql_calls.clear()
    send(c, "undo", id=pid, op=op, error="CLOSED_PROJECT")
    assert any(q.startswith("UPDATE projects") for q in sql_calls)
    assert membership_snapshot(c) == changed
    with db.engine.connect() as conn:
        assert conn.scalar(select(func.max(changes.c.seq))) == seq
        assert not conn.scalar(select(events.c.id).where(events.c.operation_id == op))

    send(c, "status", id=third, status="Doing")
    send(c, "undo", id=pid)
    after = membership_snapshot(c)
    assert after["links"] == before["links"] and after["relations"] == before["relations"]
    assert {p["id"]: p["revision"] for p in after["projects"]} == {owner: 71, third: 5}
