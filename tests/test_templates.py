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
