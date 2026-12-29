from app.core.types import uid
from sqlalchemy import select
from app.modules.notes.schema import versions


def save(c, proof, *, op=None, **data):
    return c.post(
        "/api/v1/templates",
        json={
            **{
                k: proof[k]
                for k in ("library_id", "library_epoch", "edit_token", "authorization_version")
            },
            "expected_revision": proof["revision"],
            "operation_id": op or uid(),
            **data,
        },
    )


def read(c):
    return c.get("/api/v1/templates").json()["data"]


def test_project_and_template_proofs_use_the_same_snapshot_but_stay_scoped(client, db, sql_calls):
    from app.infrastructure.edit import proof
    from app.infrastructure.schema import heads
    from test_projects import send, view

    sql_calls.clear()
    templates = read(client)["proof"]
    board = view(client)
    projects = board["proof"]
    reads = [q for q in sql_calls if "FROM library_heads" in q]
    assert len(reads) == 2 and all("authorization_version" in q and "last_change_seq" in q for q in reads)
    with db.engine.connect() as conn:
        lib = db.identity(conn)
        seq = conn.scalar(select(heads.c.last_change_seq).where(heads.c.library_id == lib["id"]))
        current = dict(id=lib["id"], revision=seq)
        assert templates == proof(db, conn, lib, "templates", current, {})
        assert projects == proof(db, conn, lib, "projects", current, {"enabled": board["enabled"]})
    send(client, "create", title="请勿写入", proof=templates, error="EDIT_TOKEN_INVALID")
    cmd = dict(action="apply", kind="project", title="日程")
    wrong = save(client, projects, **cmd)
    assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "EDIT_TOKEN_INVALID"
    sql_calls.clear()
    send(client, "create", title="发布", proof=projects)
    stale = save(client, templates, **cmd)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    reads = [q for q in sql_calls if "FROM library_heads" in q]
    assert len(reads) == 2 and all("FOR UPDATE" in q for q in reads)
    assert len(view(client)["projects"]) == 1


def test_template_project_replay(client):
    proof = read(client)["proof"]
    base = dict(kind="project", title="发布", body="- [ ] 示例")
    steps = [dict(title=s, offset=i) for i, s in enumerate(["需求", "开发", "回归", "发布"])]
    result = save(client, proof, action="publish", steps=steps, **base)
    assert result.status_code == 200, result.text
    data = read(client)
    chosen = [
        dict(steps[i], day=d) for i, d in [(0, "2026-12-16"), (2, "2026-12-20"), (3, "2026-12-21")]
    ]
    cmd = dict(
        **base,
        id=data["items"][0]["id"],
        steps=chosen,
        start="2026-12-16",
        action="apply",
        op=uid(),
    )
    first = save(client, data["proof"], **cmd)
    assert first.status_code == 200, first.text
    replay = save(client, data["proof"], **cmd)
    assert replay.json()["data"] == first.json()["data"]
    board = client.get("/api/v1/projects").json()["data"]
    assert len(board["projects"]) == 1 and board["projects"][0]["description"] == base["body"]
    assert len(board["links"]) == len(board["tasks"]) == 3
    tasks = client.get("/api/v1/tasks").json()["data"]["items"]
    assert {t["plan_start"] for t in tasks} == {s["day"] for s in chosen}


def test_republish_only_changes_the_chosen_template_and_rejects_wrong_kind(client, sql_calls):
    first = read(client)
    parent = first["folders"][0]["id"]
    args = dict(action="publish", kind="note", title="  刊发  ", body="文本" * 3000, folder_id=parent)
    created = save(client, first["proof"], **args).json()["data"]
    page = read(client)
    original = dict(**created, library_id=page["proof"]["library_id"], kind="note",
                    title="刊发", body=args["body"], folder_id=parent, steps=[])
    assert page["items"] == [original]
    assert set(page["folders"][0]) == {"id", "name", "parent_id"}
    wrong = save(client, page["proof"], id=created["id"], **{**args, "kind": "task"})
    assert wrong.status_code == 404 and wrong.json()["error"]["code"] == "NOT_FOUND"
    sql_calls.clear()
    edit = save(client, page["proof"], id=created["id"], **{**args, "body": "新"})
    assert edit.json()["data"] == {"id": created["id"], "revision": 2}
    assert all("templates.body" not in q for q in sql_calls if "FROM templates" in q)
    after = read(client)
    assert after["items"] == [{**original, "revision": 2, "body": "新"}]
    conflict = save(client, after["proof"], **args)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "NAME_CONFLICT"


def test_template_tasks_keep_failure_order_atomicity_events_and_replay(client, db, sql_calls):
    from app.infrastructure.schema import changes, events
    from app.modules.tasks.schema import tasks
    from test_projects import view

    steps = [dict(title=f"  步骤 {i} ", day="2026-12-26") for i in range(100)]
    proof = read(client)["proof"]
    args = dict(action="apply", kind="project", title="正式", steps=steps)
    steps[71]["title"], steps[72]["day"] = " ", None
    for message in ("Check task fields", "Check task date"):
        failed = save(client, proof, **args)
        assert failed.status_code == 422 and failed.json()["error"]["message"] == message
        board = view(client)
        assert not (board["projects"] or board["links"] or board["tasks"])
        assert read(client)["proof"] == proof
        steps[71]["title"] = "步骤 71"
    steps[72]["day"] = "2026-12-26"
    op = uid()
    sql_calls.clear()
    first = save(client, proof, op=op, **args)
    assert first.status_code == 200 and first.json()["data"]["count"] == 100
    assert not any("FROM project_links" in q for q in sql_calls)
    assert sum(q.startswith("INSERT INTO tasks ") for q in sql_calls) == 4
    assert sum(q.startswith("INSERT INTO project_links") for q in sql_calls) == 1
    pid = first.json()["data"]["id"]
    again = save(client, proof, op=op, **args)
    assert again.headers["x-operation-replayed"] == "true"
    assert again.json()["data"] == first.json()["data"]
    board = view(client)
    assert len(board["projects"]) == 1 and len(board["tasks"]) == len(board["links"]) == 100
    members = {i["target_id"] for i in board["links"]
               if i["owner_id"] == pid and i["role"] == "member" and i["kind"] == "task"}
    with db.engine.connect() as conn:
        created = dict(conn.execute(select(tasks.c.id, tasks.c.title)).all())
        assert set(created) == members
        timeline = list(conn.scalars(select(changes.c.entity_id).where(
            changes.c.seq > int(proof["revision"])
        ).order_by(changes.c.seq)))
        assert timeline[0] == pid
        assert [created[k] for k in timeline[1:]] == [f"步骤 {i}" for i in range(100)]
        rows = conn.execute(select(events).where(events.c.operation_id == op)).mappings().all()
        assert len(rows) == 101 and {e["entity_id"] for e in rows} == members | {pid}
        for e in rows:
            assert e["action"] == "create" and e["after_revision"] == 1
            assert e["before_revision"] is None and e["item"] == 0
            if e["entity_type"] == "task":
                assert e["delta"] == dict(
                    fields=["description", "plan_kind", "plan_start", "priority", "status", "task_type", "title"],
                    added=[], removed=[],
                )


def test_template_replace_guard(client, db):
    c = client
    draft = dict(action="apply", kind="note", title="标题", body="原稿")
    created = save(c, read(c)["proof"], **draft)
    id = created.json()["data"]["id"]
    row = c.get("/api/v1/notes/" + id).json()["data"]
    cmd = dict(
        draft,
        note_id=id,
        note_revision=row["revision"],
        note_token=row["edit_token"],
        body="新内容",
    )
    assert save(c, read(c)["proof"], **cmd).status_code == 200
    cmd["replace"] = True
    assert save(c, read(c)["proof"], **cmd).status_code == 409
    row = c.get("/api/v1/notes/" + id).json()["data"]
    assert row["markdown"] == "原稿\n\n新内容"
    cmd.update(note_revision=row["revision"], note_token=row["edit_token"])
    assert save(c, read(c)["proof"], **cmd).status_code == 200
    with db.engine.connect() as conn:
        assert (
            conn.scalar(select(versions.c.markdown).where(versions.c.note_id == id))
            == row["markdown"]
        )


def test_folder_binding_only_applies_on_explicit_create(client):
    c = client
    board = read(c)
    folder = board["folders"][0]["id"]
    result = save(
        c,
        board["proof"],
        action="publish",
        kind="note",
        title="会议",
        body="## 会后",
        folder_id=folder,
    )
    assert result.status_code == 200
    binding = c.get(
        "/api/v1/templates", params={"folder_id": folder, "binding_only": "true"}
    ).json()["data"]
    assert binding == {"nearest": result.json()["data"]["id"]}
    blank = save(
        c, read(c)["proof"], action="apply", kind="note", title="空白", body="", folder_id=folder
    )
    assert c.get("/api/v1/notes/" + blank.json()["data"]["id"]).json()["data"]["markdown"] == ""
