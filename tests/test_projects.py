from app.core.types import uid
from app.supervisor.backup import backup
from api_client import post
from note_commands import submit_resource as submit
from project_commands import send, view


def test_project_response_keeps_calendar_dates_nested_values_and_distinct_utc_formats(client, db):
    from datetime import date, datetime

    from sqlalchemy import update
    from app.modules.projects.schema import projects
    from app.modules.tasks.schema import tasks

    pid = send(client, "create", title="项目")["id"]
    tid = post(client, "/tasks", title="计划").json()["data"]["id"]
    updated = datetime(2027, 1, 1, 0, 0, 0)
    closed = updated.replace(microsecond=123456)
    milestones = [dict(title="里程碑", done=True, date=None, details={"ids": [], "flag": False})]
    with db.engine.begin() as conn:
        conn.execute(update(projects).where(projects.c.id == pid).values(
            start_date=date(2026, 12, 31), end_date=updated.date(), milestones=milestones,
            updated_at=updated, completed_at=closed, origin={"name": "来源", "_sa_state": "internal"}))
        conn.execute(update(tasks).where(tasks.c.id == tid).values(
            due_date=updated.date(), cancelled_at=closed, trashed_at=updated))

    data = client.get("/api/v1/projects", params={"task_id": tid}).json()["data"]
    project, = data["projects"]
    assert project["updated_at"] == "2027-01-01T00:00:00"
    assert project["completed_at"] == "2027-01-01T00:00:00.123456Z"
    assert project["start_date"] == "2026-12-31" and project["end_date"] == "2027-01-01"
    assert project["milestones"] == milestones and project["origin"] == {"name": "来源"}
    task, = data["tasks"]
    assert task["cancelled_at"] == closed.isoformat() and task["trashed_at"] == updated.isoformat()
    assert task["due_date"] == data["task"]["due_date"] == "2027-01-01"
    assert data["task"]["trashed_at"] == "2027-01-01T00:00:00.000000Z"
    assert data["task"]["cancelled_at"] == "2027-01-01T00:00:00.123456Z"


def test_project_close_and_membership(client):
    c = client
    project = send(c, "create", title="稿件")["id"]
    token = view(c)["proof"]
    task = send(c, "link", id=project, title="书评")["target_id"]
    send(c, "status", id=project, status="Done", proof=token, error="REVISION_CONFLICT")
    send(c, "status", id=project, status="Done", error="OPEN_MEMBERS")
    sub = send(c, "create", title="校订", parent_id=project)["id"]
    send(c, "link", id=sub, target_id=task, error="TRANSFER_REQUIRED")
    send(c, "link", id=sub, target_id=task, transfer=True)
    send(c, "status", id=project, status="Done", error="OPEN_MEMBERS")
    send(c, "complete", id=task)
    send(c, "status", id=sub, status="Done")
    send(c, "status", id=project, status="Done")
    assert all(p["completed_at"] for p in view(c)["projects"])


def test_active_members_focus_and_waiting_have_distinct_completion_rules(client, db, sql_calls):
    from sqlalchemy import update
    from app.core.types import now
    from app.modules.tasks.schema import tasks

    project = send(client, "create", title="进度")["id"]
    main = send(client, "link", id=project, title="起草")["target_id"]
    children = [send(client, "relation", id=main, title=title)["id"]
                for title in ("进行中", "已完成", "已取消", "回收站", "已提升")]
    active, done, cancelled, trashed, promoted = children
    send(client, "relation", id=main, target_id=cancelled, relation="wait")
    with db.engine.begin() as conn:
        for tid, fields in (
            (done, dict(completed_at=now(), status="Done")),
            (cancelled, dict(cancelled_at=now())),
            (trashed, dict(trashed_at=now())),
            (promoted, dict(promoted_project_id=uid())),
        ):
            conn.execute(update(tasks).where(tasks.c.id == tid).values(**fields))

    targets = client.get("/api/v1/focus/targets").json()["data"]
    assert {r["id"] for r in targets if r["kind"] == "task"} == {active, main}
    resources = client.get("/api/v1/resources").json()["data"]
    assert {r["id"] for r in resources["tasks"]} == {active, main, done}
    def finish(*, error=None, reason=None):
        # Get the page proof before measuring just this write.
        proof = view(client)["proof"]
        sql_calls.clear()
        send(client, "complete", id=main, proof=proof, error=error, reason=reason)
        checks = [s for s in sql_calls if "JOIN task_relations" in s and "LIMIT" in s]
        assert len(checks) == 1
        assert checks[0].count("JOIN task_relations") == (1 if reason and reason.strip() else 2)

    finish(error="OPEN_CHILDREN")
    finish(error="OPEN_CHILDREN", reason="前置不阻止")
    send(client, "upgrade", id=main, child_actions={active: "detach", done: "move"},
         error="OPEN_CHILDREN")
    pid = send(client, "upgrade", id=main, child_actions={active: "detach"})["id"]
    snapshot = view(client)
    assert {r["task_id"] for r in snapshot["relations"] if r["kind"] == "parent"} == {
        done, cancelled, trashed, promoted
    }
    send(client, "undo", id=pid)
    send(client, "complete", id=active)
    finish(error="BLOCKED_TASK")
    finish(error="BLOCKED_TASK", reason="  ")
    finish(reason="取消的前置任务已确认")
    send(client, "status", id=project, status="Done")


def test_task_link_roles_replay_and_transfer_keep_owner_revisions(client, sql_calls):
    left, right = [send(client, "create", title=name)["id"] for name in ("甲", "乙")]
    task = post(client, "/tasks", title="核对").json()["data"]["id"]

    def link(pid, **fields):
        return send(client, "link", id=pid, target_id=task, **fields)

    def check(left_rev, right_rev, **roles):
        page = view(client)
        assert {p["id"]: int(p["revision"]) for p in page["projects"]} == {
            left: left_rev,
            right: right_rev,
        }
        ids = {"left": left, "right": right}
        assert {(s["owner_id"], s["target_id"], s["role"]) for s in page["links"]} == {
            (ids[k], task, role) for k, role in roles.items()
        }

    link(left)
    check(2, 1, left="member")
    sql_calls.clear()
    link(left)
    assert not any(q.startswith(("DELETE FROM project_links", "INSERT INTO project_links"))
                   for q in sql_calls)
    link(right, role="reference")
    check(3, 2, left="member", right="reference")
    link(right, error="TRANSFER_REQUIRED")
    check(3, 2, left="member", right="reference")
    transfer = dict(op=uid(), transfer=True, proof=view(client)["proof"])
    receipt = link(right, **transfer)
    check(4, 3, right="member")
    link(right, role="reference")
    link(left)
    assert link(right, **transfer) == receipt
    check(5, 4, left="member", right="reference")
    link(left, remove=True)
    link(right)
    check(6, 5, right="member")


def test_project_links_validate_targets_without_changing_materials(client, db, sql_calls):
    from sqlalchemy import update
    from app.core.types import now
    from app.modules.notes.schema import notes
    from app.modules.tasks.schema import tasks

    c = client
    area = send(c, "create", title="出版", owner_type="area")["id"]
    pid = send(c, "create", title="随笔", area_id=area)["id"]
    task = send(c, "link", id=pid, title="翻译")["target_id"]
    title = "终审"
    child = send(c, "relation", id=task, title=title)["id"]
    note = send(c, "link", id=pid, title="素材", kind="note")["target_id"]
    clip = submit(c, "clips", title="背景", excerpt="资料" * 500)["id"]

    for kind, target in (("note", note), ("task", child), ("clip", clip)):
        proof = view(c)["proof"]
        sql_calls.clear()
        assert send(c, "link", proof=proof, id=pid, kind=kind, target_id=target)["target_id"] == target
        assert not any(q.startswith("DELETE FROM project_links") for q in sql_calls)
        assert not any(q.startswith("SELECT project_links.owner_id") for q in sql_calls)
        assert not any(field in statement for statement in sql_calls
                       for field in ("notes.markdown", "tasks.description", "clips.excerpt"))
    for kind in ("task", "note", "clip", "delivery", "card"):
        send(c, "link", id=pid, kind=kind, target_id=uid(), error="NOT_FOUND")
    send(c, "link", id=pid, kind="task", remove=True, error="INVALID_INPUT")

    with db.engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == child).values(trashed_at=now()))
        conn.execute(update(notes).where(notes.c.id == note).values(state="trashed"))
    send(c, "link", id=pid, kind="task", target_id=child, error="INACTIVE_TASK")
    send(c, "link", id=pid, kind="note", target_id=note, error="NOTE_DELETED")
    send(c, "link", id=pid, kind="note", target_id=note, remove=True)
    data = view(c)
    assert {link["target_id"] for link in data["links"]} == {pid, task, child, clip}
    assert next(row for row in data["tasks"] if row["id"] == child)["title"] == title
    assert c.get("/api/v1/resources/clips/" + clip).json()["data"]["excerpt"] == "资料" * 500


def test_parent_edits_and_repeated_task_relations_keep_original_guard_order(client, db):
    from sqlalchemy import update
    from app.core.types import now
    from app.modules.tasks.schema import tasks

    c = client
    root = send(c, "create", title="主项目")["id"]
    sub = send(c, "create", title="子项目", parent_id=root)["id"]
    leaf = send(c, "create", title="分支", parent_id=sub)["id"]
    for pid in (root, sub, leaf):
        send(c, "edit", id=root, title="重新归类", parent_id=pid, error="CYCLE")
    send(c, "edit", id=leaf, title="移动", parent_id=root)

    a, b = (post(c, "/tasks", title=k).json()["data"]["id"] for k in ("记录", "反馈"))
    send(c, "relation", id=a, target_id=b)
    first = view(c)
    send(c, "relation", id=a, target_id=b)
    assert view(c) == first
    send(c, "relation", id=b, target_id=b, error="CYCLE")
    for _ in range(2):
        send(c, "relation", id=a + " ", target_id=b + " ", remove=True)
    rows = {t["id"]: t["revision"] for t in view(c)["tasks"]}
    assert rows == {a: 1, b: 4}
    send(c, "complete", id=a)
    send(c, "relation", id=a, target_id=b, error="INACTIVE_TASK")
    send(c, "relation", id=b, target_id=a, relation="wait")
    with db.engine.begin() as conn:
        conn.execute(update(tasks).where(tasks.c.id == b).values(trashed_at=now()))
    send(c, "relation", id=uid(), target_id=b, error="NOT_FOUND")
    send(c, "relation", id=a, target_id=b, error="INACTIVE_TASK")


def test_upgrade_chain(client, db):
    c = client
    pid = send(c, "create", title="论文")["id"]
    tid = send(c, "link", id=pid, title="调研")["target_id"]
    sub = send(c, "relation", id=tid, title="阅读")["id"]
    send(c, "complete", id=tid, error="OPEN_CHILDREN")
    send(c, "relation", id=sub, target_id=tid, error="CYCLE")
    send(c, "relation", id=tid, target_id=sub, relation="wait")
    send(c, "relation", id=sub, target_id=tid, relation="wait", error="CYCLE")
    cmd = dict(proof=view(c)["proof"], id=tid, op=uid(), child_actions={sub: "move"})
    target = send(c, "upgrade", **cmd)["id"]
    assert send(c, "upgrade", **cmd)["id"] == target
    assert c.get("/api/v1/tasks/" + tid).json()["data"]["promoted_project_id"] == target
    assert tid not in {r["id"] for r in c.get("/api/v1/tasks").json()["data"]["items"]}
    send(c, "undo", id=target)
    assert len(view(c)["projects"]) == 1
    new = send(c, "upgrade", id=tid, child_actions={sub: "move"})["id"]
    send(c, "link", id=new, kind="note", title="结论")
    send(c, "undo", id=new, error="PROMOTION_CHANGED")
    send(c, "undo", id=new, keep=True)
    assert len(view(c)["projects"]) == 2
    backup(db, db.config.root / "backups" / "projects.zip")


def test_field_invalid_title_keeps_old_values_and_conversion_error_order(client):
    p = send(client, "create", title="小组")["id"]
    fid = send(client, "field", title="归档", kind="project")["id"]
    args = dict(kind="project", id=fid)
    change = dict(**args, field_type="boolean")
    send(client, "value", **args, target_id=p, value="no")
    before = view(client)
    send(client, "field", **change, title=" ", error="CONVERSION_FAILED")
    assert view(client) == before
    send(client, "value", **args, target_id=p, value="False")
    before = view(client)
    send(client, "field", **change, title=" ", error="INVALID_INPUT")
    assert view(client) == before
    send(client, "field", **change, title="已归档")
    assert view(client)["values"][0]["value"] is False
    send(client, "value", **args, target_id=p, value=True)
    assert view(client)["values"][0]["value"] is True


def test_field_conversion_is_atomic_and_keeps_json_types_and_receipts(client, db, sql_calls):
    from sqlalchemy import select
    from app.modules.projects.schema import values, fields

    c = client
    first = send(c, "create", title="甲")["id"]
    ref = send(c, "field", kind="project", title="折算")["id"]
    other = send(c, "field", kind="project", title="保留")["id"]
    params = dict(kind="project", id=ref, target_id=first)
    send(c, "value", **params, value="")
    send(c, "value", **params, value="")
    send(c, "value", id=other, kind="project", target_id=first, value="留作原样")
    mixed = {uid(): str(i) for i in range(259)}
    last = max(mixed)
    with db.engine.begin() as conn:
        lid = conn.scalar(select(fields.c.library_id).where(fields.c.id == ref))
        conn.execute(values.insert(), [
            dict(library_id=lid, field_id=ref, target_id=k, value="无效" if k == last else v)
            for k, v in mixed.items()
        ])
    before = view(c)
    edit = dict(kind="project", id=ref, title="换算", field_type="number")
    send(c, "field", **edit, error="CONVERSION_FAILED")
    assert view(c) == before
    with db.engine.begin() as conn:
        conn.execute(values.update().where(values.c.field_id == ref, values.c.target_id == last)
                     .values(value=mixed[last]))
    proof, op = before["proof"], uid()
    sql_calls.clear()
    saved = send(c, "field", **edit, proof=proof, op=op)
    writes = [q for q in sql_calls if "object_values" in q and not q.startswith("SELECT")]
    assert 1 <= len(writes) <= 5
    after = view(c)
    assert saved == send(c, "field", **edit, proof=proof, op=op)
    assert view(c) == after
    field = next(f for f in after["fields"] if f["id"] == ref)
    assert (field["title"], field["type"], int(field["revision"])) == ("换算", "number", 4)
    seen = {(r["field_id"], r["target_id"]): r["value"] for r in after["values"]}
    assert seen.pop((other, first)) == "留作原样" and seen.pop((ref, first)) is None
    assert seen == {(ref, k): float(v) for k, v in mixed.items()}
    assert all(type(v) in (int, float) for v in seen.values())
    send(c, "value", **params, value=False, error="CONVERSION_FAILED")
    send(c, "value", **params, value=0)
    send(c, "field", id=ref, kind="project", title="复原", field_type="text")
    current = {r["target_id"]: r["value"] for r in view(c)["values"] if r["field_id"] == ref}
    assert current == {key: str(float(v)) for key, v in {**mixed, first: 0}.items()}


def test_area_and_fields(client):
    c = client
    area = send(c, "create", title="个人成长", owner_type="area")["id"]
    nid = send(c, "link", id=area, owner_type="area", kind="note", title="一")["target_id"]
    pid = send(c, "create", area_id=area, title="学习")["id"]
    for _ in range(2):
        send(c, "link", id=pid, kind="note", target_id=nid)
    assert len(view(c)["links"]) == 3
    for key, value in (("boolean", False), ("number", 0), ("text", "abc")):
        fid = send(c, "field", kind="note", title=key, field_type=key)["id"]
        send(c, "value", id=fid, kind="note", target_id=nid, value=value)
    send(
        c,
        "field",
        kind="note",
        title="新字段",
        id=fid,
        field_type="number",
        error="CONVERSION_FAILED",
    )
    result = {r["field_id"]: r["value"] for r in view(c)["values"]}
    assert result[fid] == "abc"
    assert any(x is False for x in result.values())
    assert any(type(x) in (float, int) and x == 0 for x in result.values())
    send(c, "status", id=area, owner_type="area", status="Archived")
    assert len(view(c)["links"]) == 3
