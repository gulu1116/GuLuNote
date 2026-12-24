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
