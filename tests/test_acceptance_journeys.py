"""End-to-end API journeys assert stable identities and persisted business state."""

from app.core.types import uid
from app.worker.main import run_once
from test_notes import post
from test_object_fields import command


def put(client, path, **fields):
    result = client.put(
        "/api/v1" + path, json={"operation_id": uid(), "library_epoch": client.epoch, **fields}
    )
    assert result.status_code == 200, result.text
    return result.json()["data"]


def test_move_rename_tags_and_backlinks_preserve_note_identity(client, db):
    roots = {
        r["code"]: r["root_folder_id"]
        for r in client.get("/api/v1/sections").json()["data"]["items"]
    }
    folder = post(client, "/folders", parent_id=roots["work"], name="项目").json()["data"]["id"]
    note = post(client, "/notes", title="资料", folder_id=folder).json()["data"]["id"]
    source = post(client, "/notes", markdown=f"[资料](note:{note})").json()["data"]["id"]
    tag = post(client, "/tags", name="回归").json()["data"]["id"]
    assert tag in {t["id"] for t in client.get("/api/v1/tags").json()["data"]["items"]}
    children = client.get(f"/api/v1/folders/{roots['work']}/children").json()["data"]["items"]
    assert [row["id"] for row in children] == [folder]
    impact = client.get(f"/api/v1/folders/{folder}/impact").json()["data"]
    assert impact["notes"] == 1 and impact["descendants"] == 0

    def current():
        return client.get(f"/api/v1/notes/{note}").json()["data"]

    path = f"/api/v1/notes/{note}"
    for action in ("favorite", "pin"):
        assert client.put(path + "/" + action, json=command(current(), value=True)).status_code == 200
    assert client.patch(
        path + "/metadata", json=command(current(), add_tag_ids=[tag, tag])
    ).status_code == 200
    assert current()["tags"] == ["回归"]
    put(client, f"/folders/{folder}/name", expected_revision="1", name="改名项目")
    tree = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    assert (
        post(
            client,
            f"/folders/{folder}/move",
            expected_revision="2",
            expected_tree_revision=tree,
            target_parent_id=roots["study"],
        ).status_code
        == 200
    )
    path = client.get(f"/api/v1/folders/{folder}/path").json()["data"]["items"]
    assert path[-1]["name"] == "改名项目" and path[0]["id"] == roots["study"]
    assert current()["is_favorite"] and current()["is_pinned"] and current()["folder_id"] == folder
    assert [
        n["id"] for n in client.get(f"/api/v1/notes/{note}/backlinks").json()["data"]["items"]
    ] == [source]
    assert post(client, f"/tags/{tag}/delete", expected_revision="1").status_code == 200
    assert current()["tags"] == []
    before = current()
    assert client.patch(
        f"/api/v1/notes/{note}/metadata",
        json=command(before, expected_tree_revision=before["tree_revision"],
                     target_folder_id=roots["inbox"]),
    ).status_code == 200
    assert current()["folder_id"] == roots["inbox"]
    assert current()["id"] == note and not current()["is_favorite"]
    assert client.get(f"/api/v1/folders/{folder}/impact").json()["data"]["notes"] == 0
    preview = post(client, "/deletion-previews", target_type="note", target_id=source).json()[
        "data"
    ]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    assert run_once(db)
    assert client.get(f"/api/v1/notes/{note}/backlinks").json()["data"]["items"] == []


def test_backlinks_keep_live_order_and_offsets_without_stale_sources(client, db):
    from sqlalchemy import select, update
    from app.modules.assets.schema import links
    from app.modules.catalog.schema import folders
    from app.modules.notes.schema import notes

    target = post(client, "/notes", title="目标").json()["data"]
    tid, root = target["id"], target["folder_id"]
    hidden = post(client, "/folders", parent_id=root, name="待删目录").json()["data"]["id"]
    child = post(client, "/folders", parent_id=hidden, name="其下").json()["data"]["id"]
    link = f"[目标](note:{tid})"
    body = f"# 章节\r\n\r\n🌙 {link}\r\n\r\n`{link}`\r\n\r\n> {link}"
    sources = [post(client, "/notes", title=f"引用 {i}", folder_id=child if i == 0 else root,
                    markdown=body).json()["data"]["id"] for i in range(9)]
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == hidden).values(state="trashed"))
        conn.execute(update(notes).where(notes.c.id == sources[1]).values(state="trashed"))
        conn.execute(update(notes).where(notes.c.id == sources[2]).values(markdown="旧索引"))
        conn.execute(links.insert().values(library_id=target["library_id"], source_id=uid(), target_id=tid))
        ids = conn.scalars(select(links.c.source_id).where(
            links.c.target_id == tid, links.c.library_id == target["library_id"]))
        expected = [id for id in ids if id in sources[3:]]
    rows = client.get(f"/api/v1/notes/{tid}/backlinks").json()["data"]["items"]
    assert len(rows) == 6 and [row["id"] for row in rows] == expected
    for row in rows:
        assert row["count"] == 2 and not {"markdown", "blocked", "folder"}.intersection(row)
        hits = [(m["line"], m["column"], m["heading"]) for m in row["locations"]]
        assert hits == [(3, 3, "章节"), (7, 2, "章节")]
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == tid).values(state="trashed"))
    assert client.get(f"/api/v1/notes/{tid}/backlinks").status_code == 410


def test_task_rescheduling_completion_undo_and_deletion(client):
    note = post(client, "/notes", title="关联资料").json()["data"]["id"]
    task = post(
        client,
        "/tasks",
        title="长期事项",
        description="检索词",
        due_date="2026-12-31",
        note_ids=[note],
    ).json()["data"]["id"]

    def proof():
        row = client.get(f"/api/v1/tasks/{task}").json()["data"]
        return {"edit_token": row["edit_token"], "library_id": row["library_id"]}

    put(
        client,
        f"/tasks/{task}",
        **proof(),
        expected_revision="1",
        title="本周事项",
        description="检索词",
        plan_kind="week",
        plan_start="2026-10-19",
        due_date="2026-12-31",
        note_ids=[note],
    )
    found = client.get(
        "/api/v1/tasks", params={"view": "week", "anchor_date": "2026-10-23", "q": "检索词"}
    ).json()["data"]["items"]
    assert len(found) == 1 and found[0]["id"] == task and found[0]["due_date"] == "2026-12-31"
    assert (
        client.get("/api/v1/tasks", params={"view": "day", "anchor_date": "2026-10-23"}).json()[
            "data"
        ]["items"]
        == []
    )
    put(
        client,
        f"/tasks/{task}",
        **proof(),
        expected_revision="2",
        title="具体一天",
        plan_kind="day",
        plan_start="2026-10-23",
        due_date="2026-12-31",
        note_ids=[note],
    )
    scheduled = client.get(
        "/api/v1/tasks", params={"view": "day", "anchor_date": "2026-10-23"}
    ).json()["data"]["items"]
    assert [item["id"] for item in scheduled] == [task] and scheduled[0]["due_date"] == "2026-12-31"
    put(client, f"/tasks/{task}/completion", **proof(), expected_revision="3", completed=True)
    assert client.get("/api/v1/tasks", params={"completed": False}).json()["data"]["items"] == []
    put(client, f"/tasks/{task}/completion", **proof(), expected_revision="4", completed=False)
    assert (
        len(client.get("/api/v1/tasks", params={"completed": False}).json()["data"]["items"]) == 1
    )
    assert post(client, f"/tasks/{task}/delete", expected_revision="5").status_code == 409
    deleted = post(client, f"/tasks/{task}/delete", **proof(), expected_revision="5").json()["data"]
    restored = post(
        client, f"/tasks/{task}/restore", library_id=deleted["library_id"],
        edit_token=deleted["edit_token"], expected_revision=deleted["revision"],
    ).json()["data"]
    assert restored["id"] == task and not restored["trashed_at"]
    assert client.get(f"/api/v1/tasks/{task}").json()["data"]["note_ids"] == [note]
    assert client.get(f"/api/v1/notes/{note}").status_code == 200
