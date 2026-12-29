import base64
from app.modules.transfer.archive import unpack, verify
from app.worker.main import run_once
from test_notes import post
from test_note_lifecycle import recycle


def test_export_checks_visible_notes_in_one_read_and_reports_first_failure(client, db):
    import pytest
    from sqlalchemy import event
    from app.core.errors import Problem
    from app.core.types import uid
    from app.modules.notes import service
    from app.modules.transfer.service import check_notes

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="parent").json()["data"]["id"]
    child = post(client, "/folders", parent_id=folder, name="nested").json()["data"]["id"]
    hidden = post(client, "/notes", folder_id=child).json()["data"]
    rows = [post(client, "/notes", title=str(i)).json()["data"] for i in range(4)]
    lid = hidden["library_id"]
    assert recycle(client, "folder", folder, "1").status_code == 200
    with db.engine.connect() as conn:
        queries = []
        event.listen(conn, "before_cursor_execute", lambda c, cur, sql, *args: queries.append(sql))
        check_notes(conn, lid, rows)
        assert len(queries) == 1 and "markdown" not in queries[0]
        ids = [r["id"] for r in reversed(rows)] + [rows[0]["id"]]
        found = service.get_many(conn, lid, ids)
        assert [r["id"] for r in found] == ids and len(queries) == 2
        assert not ({"blocked", "folder"} & found[0].keys())
        missing = {"id": uid()}
        for pair, status in (([hidden, missing], 410), ([missing, hidden], 404)):
            with pytest.raises(Problem) as err:
                check_notes(conn, lid, rows + pair)
            assert err.value.status == status
            assert err.value.code == ("NOTE_DELETED" if status == 410 else "NOT_FOUND")


def test_folder_roundtrip_is_relative_and_ignores_trash(client, db, tmp_path):
    c = client
    root = c.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    a = post(c, "/folders", parent_id=root, name="source").json()["data"]["id"]
    b = post(c, "/folders", parent_id=a, name="child").json()["data"]["id"]
    target = post(c, "/folders", parent_id=root, name="destination").json()["data"]["id"]
    keep = post(c, "/notes", folder_id=a, title="top", markdown="top body").json()["data"]["id"]
    child = post(c, "/notes", folder_id=b, title="child", markdown="child body").json()["data"][
        "id"
    ]
    trashed = post(c, "/notes", folder_id=a, title="trashed").json()["data"]["id"]
    assert recycle(c, "note", trashed, "1").status_code == 200
    e = post(c, "/exports", kind="folder_zip", target_ids=[a]).json()["data"]
    for _ in range(10):
        run_once(db)
        if c.get(f"/api/v1/jobs/{e['job_id']}").json()["data"]["state"] == "succeeded":
            break
    blob = c.get(f"/api/v1/transfers/{e['transfer_id']}/download")
    assert blob.status_code == 200
    file = tmp_path / "folder.zip"
    file.write_bytes(blob.content)
    manifest = verify(unpack(file), "gulunote-export")
    rows = {n["source_id"]: n for n in manifest["notes"]}
    assert set(rows) == {keep, child}
    assert rows[keep]["folder"] == []
    assert rows[child]["folder"] == ["child"]
    preview = post(
        c,
        "/imports/prepare",
        target_folder_id=target,
        archive_base64=base64.b64encode(blob.content).decode(),
    ).json()["data"]
    imported = post(
        c, f"/imports/{preview['transfer_id']}/commit", preview_token=preview["preview_token"]
    ).json()["data"]
    actual = [c.get(f"/api/v1/notes/{nid}").json()["data"] for nid in imported["imported"]]
    assert next(n for n in actual if n["title"] == "top")["folder_id"] == target
    assert sorted(n["markdown"] for n in actual) == ["child body", "top body"]


def test_markdown_import_is_targeted_recoverable_and_skip_safe(client):
    c = client
    root = c.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(c, "/folders", parent_id=root, name="destination").json()["data"]["id"]
    args = {
        "title": "same",
        "markdown": "原文",
        "target_folder_id": folder,
        "operation_id": "05307953-d169-46d1-a024-50aed94f93a7",
    }
    first = post(c, "/imports/markdown", **args)
    assert first.status_code == 200
    retry = post(c, "/imports/markdown", **args)
    assert retry.headers["x-operation-replayed"] == "true"
    assert retry.json()["data"]["id"] == first.json()["data"]["id"]
    skip = post(
        c,
        "/imports/markdown",
        title="same",
        markdown="new",
        target_folder_id=folder,
        conflict_policy="skip",
    )
    assert skip.json()["data"]["skipped"] is True
    original = c.get("/api/v1/notes/" + first.json()["data"]["id"]).json()["data"]
    assert original["folder_id"] == folder and original["markdown"] == "原文"


def test_cross_folder_links_roundtrip_preserves_code_and_references(client, db, tmp_path):
    from urllib.parse import quote

    root = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]
                if s["code"] == "work")
    sub = post(client, "/folders", parent_id=root, name="子 目录").json()["data"]["id"]
    target = post(client, "/notes", folder_id=root, title="甲 乙", markdown="引用目标").json()["data"]
    url = "note:" + target["id"]
    body = f"[内联]({url}) 和 [引用][a]\r\n\r\n[a]: <{url}>\r\n\r\n`[原样]({url})`\r\n"
    source = post(client, "/notes", folder_id=sub, title="来源", markdown=body).json()["data"]
    export = post(client, "/exports", kind="folder_zip", target_ids=[root]).json()["data"]
    assert run_once(db)
    archive = tmp_path / "nested.zip"
    archive.write_bytes(client.get(f"/api/v1/transfers/{export['transfer_id']}/download").content)
    files = unpack(archive)
    paths = {n["source_id"]: n["path"] for n in verify(files, "gulunote-export")["notes"]}
    relative = "../" + quote(paths[target["id"]].split("/")[-1])
    assert files[paths[source["id"]]].decode() == body.replace(url, relative, 2)
    plan = post(client, "/imports/prepare",
                archive_base64=base64.b64encode(archive.read_bytes()).decode()).json()["data"]
    result = post(client, f"/imports/{plan['transfer_id']}/commit",
                  preview_token=plan["preview_token"]).json()["data"]
    copies = {n["title"]: n for n in (
        client.get("/api/v1/notes/" + nid).json()["data"] for nid in result["imported"]
    )}
    assert copies["来源"]["markdown"] == body.replace(url, "note:" + copies["甲 乙"]["id"], 2)


def test_import_hash_matches_normalized_stored_title(client, tmp_path):
    from app.core.types import content_hash
    from test_review_regressions import portable

    entries = [{"path": "a.md", "title": "  标题  "}, {"path": "b.md", "title": "  "}]
    blob = portable(tmp_path, entries, {"a.md": b"a\r\n", "b.md": b"b\n"})
    plan = post(client, "/imports/prepare", archive_base64=blob).json()["data"]
    result = post(client, f"/imports/{plan['transfer_id']}/commit",
                  preview_token=plan["preview_token"]).json()["data"]
    rows = [client.get("/api/v1/notes/" + nid).json()["data"] for nid in result["imported"]]
    assert [(r["title"], r["markdown"]) for r in rows] == [("标题", "a\r\n"), ("未命名笔记", "b\n")]
    assert all(r["content_hash"] == content_hash(r["title"], r["markdown"]) for r in rows)
