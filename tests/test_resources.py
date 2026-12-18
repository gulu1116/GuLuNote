from app.core.types import uid
from test_knowledge_workflows import edit
from test_notes import post


def submit(client, path, **fields):
    response = post(client, "/resources/" + path, **fields)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def listing(client):
    response = client.get("/api/v1/resources")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_clip_comparison_and_reading(client):
    url = "https://Example.com:443/a?topic=2&utm_medium=a#t=10"
    clip = submit(client, "clips", url=url, annotation="私有", media="播客")
    second = "https://example.com/a?utm_source=b&topic=2#t=10"
    assert submit(client, "clips", url=second) == {"duplicate": clip["id"]}
    for i in range(10):
        submit(client, "clips", url=second.replace("topic=2", f"topic={i + 3}"), media="播客")
    submit(client, "clips", excerpt="无关书籍", media="书籍")
    path = "clips/" + clip["id"]

    def count():
        return sum(c["media"] == "播客" and c["status"] != "read" for c in listing(client)["clips"])

    submit(client, path, action="append", expected_revision="1", excerpt="片段")
    submit(client, path, action="progress", expected_revision="2", progress="02:35")
    assert count() == 11
    op = uid()
    for _ in range(2):
        assert (
            submit(client, path, action="read", expected_revision="3", operation_id=op)["revision"]
            == "4"
        )
    assert count() == 10
    assert (
        post(client, "/resources/" + path, action="undo", expected_revision="3").status_code == 409
    )
    submit(client, path, action="undo", expected_revision="4")
    assert count() == 11
    for i in (5, 6):
        submit(
            client,
            path,
            action="extract",
            expected_revision=str(i),
            title=f"笔记 {i}",
            excerpt="片段",
        )
    row = listing(client)["clips"][-1]
    assert row["url"] == url and row["status"] == "reading" and row["progress"] == "02:35"
    assert len(set(row["derived"])) == 2
    detail = client.get("/api/v1/resources/" + path).json()["data"]
    assert detail["annotation"] == "私有" and detail["excerpt"] == "片段"
    for url in ["javascript:alert(1)", "https://a:b@host/path", "http://localhost:bad"]:
        assert post(client, "/resources/clips", url=url).status_code == 422


def test_fixed_delivery_protects_original(client):
    n = post(client, "/notes", title="原文").json()["data"]
    task = post(client, "/tasks", title="交付").json()["data"]
    path = (
        "/uploads/"
        + post(
            client,
            "/uploads",
            note_id=n["id"],
            category="image",
            file_name="sample.png",
            expected_bytes=7,
        ).json()["data"]["upload_id"]
    )
    assert (
        client.put(
            "/api/v1" + path + "/body",
            content=b"picture",
            headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
        ).status_code
        == 200
    )
    aid = post(client, path + "/complete").json()["data"]["asset_id"]
    body = f"![图](asset:{aid})"
    edit(client, n, body)
    fields = dict(
        title="一版",
        kind="fixed",
        note_revision="2",
        note_id=n["id"],
        delivered="2026-12-18",
        task_id=task["id"],
    )
    rid = submit(client, "outcomes", **fields)["id"]
    edit(client, n, "新内容")
    assert post(client, "/resources/outcomes", **fields).status_code == 409
    assert listing(client)["files"][0]["references"] == ["delivery"]
    preview = post(client, "/deletion-previews/originals", asset_id=aid).json()["data"]
    assert preview["protected"] == ["delivery"]
    assert (
        post(
            client, "/deletions/originals", asset_id=aid, preview_token=preview["preview_token"]
        ).status_code
        == 409
    )
    assert client.get("/api/v1/resources/outcomes/" + rid).json()["data"]["content"] == body


def test_group_removal_preserves_object_and_star(client):
    view = submit(
        client, "views", title="未完成", filters=dict(kind="task", layout="board", status="open")
    )
    group = submit(client, "groups", title="资料")
    submit(client, "stars", kind="view", target_id=view["id"], group_id=group["id"])
    submit(client, "groups/" + group["id"] + "/delete", expected_revision="1")
    result = listing(client)
    assert result["stars"][0]["group_id"] is None and result["views"][0]["id"] == view["id"]
    submit(client, "views/" + view["id"] + "/delete", expected_revision="1")
    assert not listing(client)["stars"]


def test_disabled_clip_preserves_data_and_blocks_writes(client, db):
    from app.infrastructure.schema import settings

    c = submit(client, "clips", excerpt="保留")
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        conn.execute(
            settings.insert().values(
                library_id=lib["id"], key="clips_enabled", value_json=False, revision=1
            )
        )
    assert not listing(client)["clips"]
    assert client.get("/api/v1/resources/clips/" + c["id"]).status_code == 403
    assert post(client, "/resources/clips", excerpt="拒绝").status_code == 403
    with db.engine.begin() as conn:
        conn.execute(
            settings.update()
            .where(settings.c.key == "clips_enabled")
            .values(value_json=True, revision=2)
        )
    assert listing(client)["clips"][0]["id"] == c["id"]
