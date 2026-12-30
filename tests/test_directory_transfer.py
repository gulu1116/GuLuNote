import base64
import pytest
from sqlalchemy import select
from app.core.errors import Problem
from app.core.types import uid
from app.infrastructure.schema import changes, events
from app.modules.assets.schema import assets, links, refs
from app.modules.notes.schema import notes
from app.modules.transfer.schema import transfers
from app.modules.transfer.archive import unpack, verify
from app.worker.main import run_once
from api_client import data, post
from settings_commands import configure
from trash_commands import recycle
from asset_commands import portable


def test_export_checks_visible_notes_in_one_read_and_reports_first_failure(client, db):
    from sqlalchemy import event
    from app.modules.notes import read as note_read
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
        found = note_read.get_many(conn, lid, ids)
        assert [r["id"] for r in found] == ids and len(queries) == 2
        assert not ({"blocked", "folder"} & found[0].keys())
        assert found[-2] is not found[-1] and found[-2] == found[-1]
        headers = note_read.get_many(conn, lid, (key + " " for key in ids), body=False)
        assert headers == [{k: v for k, v in row.items() if k != "markdown"} for row in found]
        assert len(queries) == 3 and "markdown" not in queries[-1]
        headers[-1]["title"] = "独立副本"
        assert headers[-2]["title"] == found[-1]["title"]
        assert note_read.get_many(conn, lid, []) == [] and len(queries) == 3
        missing = {"id": uid()}
        for pair, status in (([hidden, missing], 410), ([missing, hidden], 404)):
            with pytest.raises(Problem) as err:
                check_notes(conn, lid, rows + pair)
            assert err.value.status == status
            assert err.value.code == ("NOTE_DELETED" if status == 410 else "NOT_FOUND")


def test_export_checks_all_requested_folders_together_before_reading_notes(client, db, sql_calls):
    root = data(client.get("/api/v1/sections"))["items"][0]["root_folder_id"]
    first, second = [data(post(client, "/folders", parent_id=root, name=str(i)))["id"] for i in range(2)]
    child = data(post(client, "/folders", parent_id=second, name="child"))["id"]
    visible = data(post(client, "/notes", folder_id=first, title="visible"))
    nested = data(post(client, "/notes", folder_id=child, title="nested"))
    sql_calls.clear()
    result = data(post(client, "/exports", kind="folder_zip", target_ids=[first + " ", child, second, child]))
    with db.engine.connect() as conn:
        snapshot = conn.scalar(select(transfers.c.payload_json).where(transfers.c.id == result["transfer_id"]))
    assert {n["id"]: n["path"][-1] for n in snapshot["notes"]} == {visible["id"]: "0", nested["id"]: "child"}
    checks = [q for q in sql_calls if "FROM folders" in q and " AS blocked" in q and "FROM notes" not in q]
    assert len(checks) == 1
    assert recycle(client, "folder", second, "1").status_code == 200
    for target, status in [(child, 410), (uid(), 404)]:
        rejected = post(client, "/exports", kind="folder_zip", target_ids=[first, target])
        assert rejected.status_code == status
    with db.engine.connect() as conn:
        assert list(conn.scalars(select(transfers.c.id))) == [result["transfer_id"]]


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


def test_import_uses_first_existing_peer_and_keeps_both_new_names(client, db, tmp_path, sql_calls):
    c = client
    inbox = next(s["root_folder_id"] for s in c.get("/api/v1/sections").json()["data"]["items"]
                 if s["code"] == "inbox")
    parent = post(c, "/folders", parent_id=inbox, name="ABC").json()["data"]["id"]
    peers = [post(c, "/notes", title="既有", folder_id=parent).json()["data"]["id"] for _ in range(2)]
    entries = [
        {"path": "a.md", "title": "既有", "folder": ["abc"]},
        {"path": "b.md", "title": "新建", "folder": ["ABC "]},
        {"path": "c.md", "title": "新建", "folder": ["abc"]},
        {"path": "d.md", "title": "既有"},
        {"path": "e.md", "title": "既有 ", "folder": ["abc"]},
    ]
    files = {item["path"]: (b"[link](a.md)" if i == 1 else str(i).encode())
             for i, item in enumerate(entries)}
    archive = portable(tmp_path, entries, files)
    plan = post(c, "/imports/prepare", archive_base64=archive).json()["data"]
    sql_calls.clear()
    result = post(c, f"/imports/{plan['transfer_id']}/commit", preview_token=plan["preview_token"],
                  conflict_policy="skip").json()["data"]
    assert result["skipped"] == ["a.md"]
    assert sum("FROM sections " in q for q in sql_calls) == 1
    assert sum("FROM notes " in q for q in sql_calls) == 1
    assert sum("folders.name_key_hash =" in q for q in sql_calls) == 1
    with db.engine.connect() as conn:
        rows = {r["id"]: r for r in conn.execute(select(notes).where(
            notes.c.id.in_(result["imported"]))).mappings()}
    assert [(rows[i]["title"], rows[i]["folder_id"], rows[i]["manual_folder"], rows[i]["markdown"])
            for i in result["imported"]] == [
        ("新建", parent, True, f"[link](note:{min(peers)})"),
        ("新建", parent, True, "2"),
        ("既有", inbox, False, "3"),
        ("既有", parent, True, "4"),
    ]


def test_import_keeps_trashed_name_reserved_and_rolls_back_new_paths(client, db, tmp_path):
    from app.modules.catalog.schema import folders

    c = client
    root = c.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    trash = post(c, "/folders", parent_id=root, name="旧目录").json()["data"]["id"]
    assert recycle(c, "folder", trash, "1").status_code == 200
    entries = [
        {"path": "a.md", "title": "尚未写入", "folder": ["新目录"]},
        {"path": "b.md", "title": "重名冲突", "folder": ["旧目录 "]},
    ]
    archive = portable(tmp_path, entries, {"a.md": b"A", "b.md": b"B"})
    plan = post(c, "/imports/prepare", archive_base64=archive, target_folder_id=root).json()["data"]
    result = post(c, f"/imports/{plan['transfer_id']}/commit", preview_token=plan["preview_token"])
    assert result.status_code == 409 and result.json()["error"]["code"] == "NAME_CONFLICT"
    with db.engine.connect() as conn:
        assert not conn.scalar(select(folders.c.id).where(folders.c.name == "新目录"))
        assert not conn.scalar(select(notes.c.id).where(notes.c.title.in_(["尚未写入", "重名冲突"])))
        assert conn.scalar(select(folders.c.state).where(folders.c.id == trash)) == "trashed"


@pytest.mark.parametrize("enabled", [True, False])
def test_import_replaces_only_its_own_derived_data_and_keeps_event_order(client, db, tmp_path, enabled, sql_calls):
    from app.modules.captures.schema import inline_todos as todos
    from app.modules.search.schema import blocks

    c = client
    outside = post(c, "/notes", title="保留", markdown="- [ ] 勾选").json()["data"]["id"]
    if not enabled:

        configure(c, inline_todos_enabled=False)
    entries = [{"path": p + ".md", "title": p} for p in ("a", "b", "c")]
    files = {"a.md": b"[B](b.md)", "b.md": "- [ ] 勾选".encode(),
             "c.md": b"![img](img.png)", "img.png": b"original"}
    preview = post(c, "/imports/prepare", archive_base64=portable(tmp_path, entries, files)).json()["data"]
    with db.engine.begin() as conn:
        payload = conn.scalar(select(transfers.c.payload_json).where(transfers.c.id == preview["transfer_id"]))
        a, b, d = [n["id"] for n in payload["notes"]]
        old = dict(conn.execute(select(todos).where(todos.c.source_id == outside)).mappings().one())
        lid = old["library_id"]
        residual, removed = uid(), uid()
        conn.execute(todos.insert().values({**old, "source_id": b, "line_id": residual}))
        conn.execute(todos.insert().values({**old, "source_id": a, "line_id": removed}))
        stale = uid()
        for nid in (a, b, d, outside):
            conn.execute(blocks.insert().values(note_id=nid, block_no=73, anchor="a", raw_excerpt="旧",
                                                source_start=0, source_end=1))
            conn.execute(links.insert().values(source_id=nid, target_id=stale, library_id=lid))
            conn.execute(refs.insert().values(asset_id=stale, ref_kind="current", ref_owner_id=nid))
    sql_calls.clear()
    result = post(c, f"/imports/{preview['transfer_id']}/commit", preview_token=preview["preview_token"])
    assert result.json()["data"]["imported"] == [a, b, d]
    for table in ("search_blocks", "note_links"):
        assert sum(q.startswith("DELETE FROM " + table) for q in sql_calls) == 1
    # Clear the group's old current links, then release the imported image's pending reference.
    drops = [q for q in sql_calls if q.startswith("DELETE FROM asset_refs")]
    assert len(drops) == 2 and "ref_owner_id" in drops[0] and "asset_id" in drops[1]
    assert sum("FROM app_settings " in q for q in sql_calls) == 1
    assert sum(q.startswith("INSERT INTO business_events ") for q in sql_calls) == 1
    assert not any("FROM inline_todos " in q for q in sql_calls if q.startswith("SELECT"))
    with db.engine.connect() as conn:
        assert list(conn.scalars(select(blocks.c.note_id).where(blocks.c.block_no == 73))) == [outside]
        assert set(conn.execute(select(links.c.source_id, links.c.target_id))) == {(outside, stale), (a, b)}
        lines = conn.execute(select(todos.c.source_id, todos.c.line_id)).all()
        if enabled:
            assert len(lines) == 2 and (outside, old["line_id"]) in lines
            assert dict(lines)[b] not in {old["line_id"], residual, removed}
        else:
            assert set(lines) == {(outside, old["line_id"]), (a, removed), (b, residual)}
        asset = payload["asset_ids"][d]["img.png"]
        assert set(conn.execute(select(refs))) == {
            (stale, "current", outside), (asset, "current", d), (asset, "explicit", d)}
        assert list(conn.scalars(select(changes.c.entity_id).where(
            changes.c.entity_id.in_([a, b, d])).order_by(changes.c.seq))) == [a, b, d]
        recorded = conn.scalars(select(events.c.entity_id).where(events.c.entity_id.in_([a, b, d])))
        assert sorted(recorded) == sorted([a, b, d])


def test_import_protects_occupied_original_and_retries_legacy_preview(client, db, tmp_path):
    from asset_commands import upload

    owner = data(post(client, "/notes", title="原有笔记"))
    occupied = upload(client, owner["id"], b"original")
    blob = portable(tmp_path, [dict(path="a.md", title="新笔记")],
                    {"a.md": b"![a](a.png)", "a.png": b"new"})
    plan = data(post(client, "/imports/prepare", archive_base64=blob))
    where = transfers.c.id == plan["transfer_id"]
    with db.engine.begin() as conn:
        payload = conn.scalar(select(transfers.c.payload_json).where(where))
        nid = payload["notes"][0]["id"]
        payload["asset_ids"][nid]["a.png"] = occupied
        conn.execute(transfers.update().where(where).values(payload_json=payload))

    path = f"/imports/{plan['transfer_id']}/commit"
    command = dict(preview_token=plan["preview_token"], operation_id=uid())
    failed = post(client, path, **command)
    assert failed.status_code == 422 and failed.json()["error"]["code"] == "ASSET_NOT_READY"
    with db.engine.begin() as conn:
        assert conn.scalar(select(transfers.c.state).where(where)) == "preview"
        payload.pop("asset_ids")
        conn.execute(transfers.update().where(where).values(payload_json=payload))

    result = data(post(client, path, **command))
    assert result["imported"] == [nid]
    assert data(post(client, path, **command)) == result
    with db.engine.connect() as conn:
        paths = {row.owner_note_id: db.asset_root / row.storage_key for row in conn.execute(select(assets))}
    assert set(paths) == {owner["id"], nid}
    assert paths[owner["id"]].read_bytes() == b"original"
    assert paths[nid].read_bytes() == b"new"


def test_import_recovers_partial_originals_and_retries_same_ids(client, db, tmp_path, monkeypatch):
    from app.modules.transfer import importer

    files = {f"{i}.txt": str(i).encode() for i in range(34)}
    body = " ".join(f"[file]({path})" for path in files)
    blob = portable(tmp_path, [dict(path="a.md", title="整批重试")], {**files, "a.md": body.encode()})
    plan = data(post(client, "/imports/prepare", archive_base64=blob))
    path = f"/imports/{plan['transfer_id']}/commit"
    cmd = dict(preview_token=plan["preview_token"], operation_id=uid())
    with db.engine.connect() as conn:
        preview = conn.scalar(select(transfers.c.payload_json).where(transfers.c.id == plan["transfer_id"]))
    nid = preview["notes"][0]["id"]
    paths = {db.asset_root / aid / "original": files[name] for name, aid in preview["asset_ids"][nid].items()}
    write = importer.durable_write
    written = []

    def fail_after_first_group(dest, content):
        write(dest, content)
        written.append(dest)
        if len(written) == 33:
            raise Problem("INTERRUPTED", "模拟中断")

    with monkeypatch.context() as patch:
        patch.setattr(importer, "durable_write", fail_after_first_group)
        assert post(client, path, **cmd).json()["error"]["code"] == "INTERRUPTED"
    assert len(written) == 33 and all(p.read_bytes() == paths[p] for p in written)
    with db.engine.connect() as conn:
        assert not conn.scalar(select(assets.c.id)) and not conn.scalar(select(refs.c.asset_id))
    importer.recover_imports(db)
    assert not any(p.exists() for p in paths)
    assert data(post(client, path, **cmd))["imported"] == [nid]
    assert all(p.read_bytes() == content for p, content in paths.items())


def test_import_checks_all_reserved_asset_ids_once_per_group_and_writes_per_note(client, db, tmp_path, sql_calls):
    entries = [dict(path=f"{i}.md", title=f"物资{i}") for i in range(3)]
    files = {name: name.encode() for name in ("a.txt", "b.txt", "c.txt")}
    source = "[A](a.txt) [B](b.txt) [C](c.txt) [重复](./a.txt)"
    blob = portable(tmp_path, entries, {**files, **{n["path"]: source.encode() for n in entries}})
    preview = data(post(client, "/imports/prepare", archive_base64=blob))
    with db.engine.connect() as conn:
        targets = conn.scalar(select(transfers.c.payload_json).where(
            transfers.c.id == preview["transfer_id"]))["asset_ids"]
    path = f"/imports/{preview['transfer_id']}/commit"
    command = dict(preview_token=preview["preview_token"], operation_id=uid())
    sql_calls.clear()
    result = data(post(client, path, **command))
    writes = [s for s in sql_calls if s.startswith("INSERT INTO assets ")]
    lookups = [s for s in sql_calls if "FROM assets " in s and "assets.owner_note_id" not in s]
    assert data(post(client, path, **command)) == result
    assert len(result["imported"]) == 3
    with db.engine.connect() as conn:
        rows = {row.id: row for row in conn.execute(select(assets))}
        assert len(rows) == 9
        for nid in result["imported"]:
            mapping = targets[nid]
            body = client.get("/api/v1/notes/" + nid).json()["data"]["markdown"]
            for filename, aid in mapping.items():
                row = rows[aid]
                assert row.owner_note_id == nid and row.original_name == filename
                assert (db.asset_root / row.storage_key).read_bytes() == files[filename]
                assert body.count("asset:" + aid) == (2 if filename == "a.txt" else 1)
            references = conn.execute(select(refs.c.asset_id, refs.c.ref_kind).where(refs.c.ref_owner_id == nid))
            assert set(references) == {(aid, k) for aid in mapping.values() for k in ("current", "explicit")}
    assert (len(lookups), len(writes)) == (1, 3)


def test_import_late_asset_failure_rolls_back_earlier_notes_and_logs(client, db, tmp_path):
    entries = [{"path": f"{i}.md", "title": str(i)} for i in range(257)]
    files = {row["path"]: b"[first](0.md)" for row in entries}
    files["256.md"] = f"![missing](asset:{uid()})".encode()
    plan = post(client, "/imports/prepare", archive_base64=portable(tmp_path, entries, files)).json()["data"]
    result = post(client, f"/imports/{plan['transfer_id']}/commit", preview_token=plan["preview_token"])
    assert result.status_code == 422 and result.json()["error"]["code"] == "ASSET_NOT_READY"
    with db.engine.connect() as conn:
        state, payload = conn.execute(select(transfers.c.state, transfers.c.payload_json).where(
            transfers.c.id == plan["transfer_id"])).one()
        assert state == "preview"
        ids = [item["id"] for item in payload["notes"]]
        for column in (notes.c.id, links.c.source_id, events.c.entity_id, changes.c.entity_id):
            assert not conn.scalar(select(column).where(column.in_(ids)))


def test_import_resolves_links_once_per_stage_and_skips_plain_text(client, tmp_path, monkeypatch):
    from app.modules.transfer import links

    parsed = []
    parse = links.parser.parse

    def count(source, *args):
        parsed.append(source)
        return parse(source, *args)

    monkeypatch.setattr(links.parser, "parse", count)
    source = "[对照][a]\r\n\r\n[a]: b.md\r\n"
    archive = portable(tmp_path, [{"path": "a.md", "title": "A"}, {"path": "b.md", "title": "B"}],
                       {"a.md": source.encode(), "b.md": b"plain"})
    plan = post(client, "/imports/prepare", archive_base64=archive).json()["data"]
    assert parsed == [source]
    result = post(client, f"/imports/{plan['transfer_id']}/commit", preview_token=plan["preview_token"])
    assert parsed == [source, source]
    first, second = result.json()["data"]["imported"]
    assert client.get("/api/v1/notes/" + first).json()["data"]["markdown"] == source.replace(
        "b.md", "note:" + second)


def test_import_hash_matches_normalized_stored_title(client, tmp_path):
    from app.core.types import content_hash

    entries = [{"path": "a.md", "title": "  标题  "}, {"path": "b.md", "title": "  "}]
    blob = portable(tmp_path, entries, {"a.md": b"a\r\n", "b.md": b"b\n"})
    plan = post(client, "/imports/prepare", archive_base64=blob).json()["data"]
    result = post(client, f"/imports/{plan['transfer_id']}/commit",
                  preview_token=plan["preview_token"]).json()["data"]
    rows = [client.get("/api/v1/notes/" + nid).json()["data"] for nid in result["imported"]]
    assert [(r["title"], r["markdown"]) for r in rows] == [("标题", "a\r\n"), ("未命名笔记", "b\n")]
    assert all(r["content_hash"] == content_hash(r["title"], r["markdown"]) for r in rows)
