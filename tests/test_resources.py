from app.core.types import uid
from api_client import post
from note_commands import edit, submit_resource as submit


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


def test_resource_index_keeps_visible_references_and_public_timestamps(client, db, sql_calls):
    from datetime import date, datetime

    from sqlalchemy import event, update
    from app.infrastructure.schema import settings
    from app.modules.assets.schema import assets, refs
    from app.modules.notes.schema import notes
    from app.modules.resources.schema import clips

    nid = post(client, "/notes", title="可见").json()["data"]["id"]
    other = post(client, "/notes", title="隐藏").json()["data"]["id"]
    clip = submit(client, "clips", excerpt="不在摘要里", annotation="保留",
                  published="2023-01-02", tags=["甲", "乙"])["id"]
    stamp = datetime(2024, 5, 2, 1, 2, 3, 42000)
    a, b, c = uid(), uid(), uid()
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        conn.execute(update(notes).where(notes.c.id == nid).values(updated_at=stamp))
        conn.execute(update(notes).where(notes.c.id == other).values(state="trashed"))
        conn.execute(update(clips).where(clips.c.id == clip).values(
            read_at=stamp, created_at=stamp, published=date(2023, 1, 2)))
        common = dict(library_id=lid, original_name="文件", bytes=0, sha256="0" * 64,
                      mime="text/plain", thumbnail_status="none", created_at=stamp)
        conn.execute(assets.insert(), [
            dict(common, id=key, storage_key=key, owner_note_id=owner, state=state)
            for key, owner, state in [(a, nid, "ready"), (b, nid, "deleted"), (c, other, "ready")]
        ])
        conn.execute(refs.insert(), [
            dict(asset_id=key, ref_kind=kind, ref_owner_id=uid())
            for key in [a, b, c] for kind in ["version", "current", "version", "explicit"]
        ])

    seen = []

    def count_refs(conn, cursor, query, *args):
        if "FROM asset_refs" in query:
            seen.append(cursor.rowcount)

    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", count_refs)
    try:
        data = listing(client)
    finally:
        event.remove(engine, "after_cursor_execute", count_refs)
    file, = data["files"]
    assert file["id"] == a and file["references"] == ["current", "explicit", "version", "version"]
    note, = data["notes"]
    assert note["id"] == nid and note["updated_at"] == file["created_at"] == stamp.isoformat()
    row, = data["clips"]
    assert row["tags"] == ["甲", "乙"] and row["published"] == "2023-01-02"
    assert row["created_at"] == "2024-05-02T01:02:03.042000Z" and row["read_at"] == stamp.isoformat()
    assert row.keys().isdisjoint({"excerpt", "annotation", "duplicate_key"})
    with db.engine.begin() as conn:
        conn.execute(update(assets).where(assets.c.id == a).values(state="deleted"))
        conn.execute(settings.insert().values(
            library_id=lid, key="clips_enabled", value_json=False, revision=1))
    sql_calls.clear()
    hidden = listing(client)
    assert not hidden["files"] and not hidden["clips"]
    assert seen == [4]
    assert not any("FROM clips" in q or "FROM asset_refs" in q for q in sql_calls)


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


def test_fixed_delivery_checks_originals_in_link_order_and_keeps_them_on_replay(client, db, sql_calls):
    from sqlalchemy import select
    from app.modules.assets.schema import assets, refs
    from app.modules.resources.schema import outcomes
    from asset_commands import upload
    from trash_commands import recycle

    source, other = [post(client, "/notes", title=t).json()["data"] for t in ["交接", "旧笔记"]]
    task = post(client, "/tasks", title="任务").json()["data"]
    ids = sorted(upload(client, source["id"], bytes([i])) for i in range(4))
    body = "\n".join(f"[文件](asset:{aid})" for aid in [*reversed(ids), ids[0]])
    edit(client, source, body)
    fields = dict(title="留档", kind="fixed", note_revision="2", note_id=source["id"],
                  delivered="2026-12-18", task_id=task["id"], operation_id=uid())

    def change(aid, **values):
        with db.engine.begin() as conn:
            conn.execute(assets.update().where(assets.c.id == aid).values(**values))

    def rejects(status, message):
        response = post(client, "/resources/outcomes", **fields)
        assert response.status_code == status and response.json()["error"]["message"] == message
        with db.engine.connect() as conn:
            assert not conn.scalar(select(outcomes.c.id))
            assert not conn.scalar(select(refs.c.asset_id).where(refs.c.ref_kind == "delivery"))

    change(ids[1], owner_note_id=other["id"])
    change(ids[2], state="deleted")
    rejects(404, "Check source file")
    change(ids[0], state="deleted")
    rejects(404, "Missing file")
    change(ids[0], state="ready")
    assert recycle(client, "note", other["id"], "1").is_success
    rejects(410, "笔记已删除或正在删除")
    change(ids[1], owner_note_id=source["id"])
    rejects(404, "Missing file")
    change(ids[2], state="ready")

    sql_calls.clear()
    saved = submit(client, "outcomes", **fields)
    assert sum("FROM assets " in s for s in sql_calls) == 1
    assert sum("INSERT INTO asset_refs" in s for s in sql_calls) == 1
    assert not any("assets.storage_key" in s for s in sql_calls)
    assert submit(client, "outcomes", **fields) == saved
    with db.engine.connect() as conn:
        row = conn.execute(select(outcomes).where(outcomes.c.id == saved["id"])).mappings().one()
        assert row["content"] == body and row["asset_ids"] == ids
        assert sorted(conn.scalars(select(refs.c.asset_id).where(
            refs.c.ref_kind == "delivery", refs.c.ref_owner_id == saved["id"]))) == ids


def test_star_transitions_keep_unfiled_views_and_favorite_notes_distinct(client, sql_calls):
    from api_client import command, data, get

    group = submit(client, "groups", title="常用")["id"]
    view = submit(client, "views", title="待办", filters=dict(kind="task", layout="list"))["id"]
    sections = get(client, "/api/v1/sections")["items"]
    root = next(s["root_folder_id"] for s in sections if s["code"] == "work")
    note = data(post(client, "/notes", title="保留", folder_id=root))["id"]
    path = "/api/v1/notes/" + note
    data(client.put(path + "/favorite", json=command(get(client, path), value=True)))

    def stars():
        return {s["target_id"]: s["group_id"] for s in listing(client)["stars"]}

    def change(target, writes=1, **fields):
        sql_calls.clear()
        args = dict(target_id=target, kind="note" if target == note else "view")
        response = post(client, "/resources/stars", **args, **fields)
        dml = ("INSERT INTO favorite_members", "UPDATE favorite_members", "DELETE FROM favorite_members")
        assert sum(sql.startswith(dml) for sql in sql_calls) == writes
        return response

    op = uid()
    assert data(change(view, operation_id=op)) == {"id": view}
    assert stars() == {view: None}
    data(change(view, writes=0))
    data(change(view, group_id=group))
    data(change(note, group_id=group))
    assert stars() == {view: group, note: group}

    data(change(view, writes=0, operation_id=op))  # A replay cannot undo the subsequent move.
    assert change(view, writes=0, remove=True).status_code == 409
    assert change(note, writes=0, previous_group=group, remove=True).status_code == 422
    assert change(note, writes=0, previous_group=group, group_id=uid()).status_code == 404
    assert stars() == {view: group, note: group}
    for target in (note, view):
        data(change(target, previous_group=group))
    assert stars() == {view: None}
    for count in (1, 0):
        data(change(view, writes=count, remove=True))
        assert not stars()

    for target in (note, view):
        data(change(target, group_id=group))
    submit(client, "groups/" + group + "/delete", expected_revision="1")
    assert stars() == {view: None}
    assert get(client, path)["is_favorite"]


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
