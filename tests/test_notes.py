import pytest

from app.core.types import uid
from app.worker.main import run_once
from api_client import post


@pytest.mark.parametrize("count", [0, 1, 127, 128, 129, 256, 513])
def test_streamed_dependencies_keep_the_original_canonical_json(count):
    from app.core.types import digest, digest_items

    rows = [
        {"revision": 2**64 - 1 - i, "meta": (i, '星🌙,"\\\n[]', None, i % 2 == 0)}
        for i in range(count)
    ]
    assert digest_items(iter(rows)) == digest(rows)


def test_history_headers_and_details_keep_the_same_scope_and_epoch(client, db, sql_calls):
    from app.core.types import content_hash, now
    from app.modules.notes.schema import versions
    from trash_commands import recycle

    note, other = [post(client, "/notes", title=name).json()["data"] for name in ("甲", "乙")]
    path = "/api/v1/notes/" + note["id"] + "/versions"
    assert client.get(path).json()["data"]["items"] == []
    stamp = now()
    keys = sorted([uid(), uid()], reverse=True)
    with db.engine.begin() as conn:
        conn.execute(versions.insert(), [
            dict(id=key, title="同一时间", markdown="正文" + key, operation_id=uid(), created_at=stamp,
                 library_id=note["library_id"], note_id=note["id"], kind="manual",
                 content_hash=content_hash("同一时间", "正文" + key))
            for key in keys
        ])
    sql_calls.clear()
    page = client.get(path).json()["data"]
    assert [v["id"] for v in page["items"]] == keys
    assert not page["has_more"] and page["next_cursor"] is None
    assert not any("note_versions.markdown" in q for q in sql_calls)
    for v in page["items"]:
        assert "markdown" not in v and v["library_epoch"] == client.epoch
        assert v["created_at"] == stamp.isoformat(timespec="microseconds") + "Z"
        body = client.get(path + "/" + v["id"] + "%20").json()["data"]
        assert body == {**v, "markdown": "正文" + v["id"]}
    assert client.get(path.replace(note["id"], other["id"]) + "/" + keys[0]).status_code == 404
    assert recycle(client, "note", note["id"], "1").is_success
    assert client.get(path).status_code == client.get(path + "/" + uid()).status_code == 410


def test_note_and_folder_reads_match_database_id_padding(client):
    note = post(client, "/notes", title="附件与历史", markdown="A").json()["data"]
    pairs = [
        ("folders", note["folder_id"], "path"),
        ("notes", note["id"], "versions"),
        ("notes", note["id"], "assets"),
    ]
    for resource, id, tail in pairs:
        base = f"/api/v1/{resource}/{id}"
        plain = client.get(f"{base}/{tail}")
        padded = client.get(f"{base}%20%20/{tail}")
        assert plain.status_code == padded.status_code == 200, tail
        assert padded.json()["data"] == plain.json()["data"]
        assert client.get(f"{base}%09/{tail}").status_code == 404
        assert client.get(f"/api/v1/{resource}/%20{id}/{tail}").status_code == 404


@pytest.mark.parametrize("action", ["pin", "auto", "manual"])
def test_write_proofs_follow_loaded_note_id(client, action):
    row = post(client, "/notes", title="原文", markdown="A").json()["data"]
    url = "/api/v1/notes/" + row["id"]
    row = client.patch(url + "/metadata", json=dict(
        operation_id=uid(), library_epoch=client.epoch, library_id=row["library_id"],
        edit_token=row["edit_token"], expected_revision=row["revision"], new_tag_names=["工作"],
    )).json()["data"]
    fields = dict(operation_id=uid(), library_epoch=client.epoch,
                  library_id=row["library_id"], edit_token=row["edit_token"])
    if action == "pin":
        fields.update(expected_revision=row["revision"], value=True)
    else:
        fields.update(writer_id=uid(), client_seq="1", base_content_hash=row["content_hash"],
                      base_revision=row["revision"], save_kind=action, title="新标题", markdown="B")
    path = url + "%20%20/" + ("pin" if action == "pin" else "content")
    result = client.put(path, json=fields)
    assert result.status_code == 200
    updated = client.get(url).json()["data"]
    assert updated["tags"] == ["工作"]
    assert updated["is_pinned"] == (action == "pin")
    assert updated["markdown"] == ("A" if action == "pin" else "B")
    receipt = result.json()["data"]
    assert receipt["edit_token"] == updated["edit_token"]
    if action != "pin":
        assert receipt["note_id"] == row["id"] + "  "
        assert receipt["snapshot_created"] == (action == "manual")
    replay = client.put(path, json=fields)
    assert replay.headers["x-operation-replayed"] == "true"
    assert replay.json()["data"] == receipt


@pytest.mark.parametrize("operation", ["upload", "template"])
def test_archived_note_edit_proof_matches_reader_for_upload_and_template(client, operation):
    created = post(client, "/notes", title="归档资料", markdown="原稿").json()["data"]
    path = "/api/v1/notes/" + created["id"]

    def scope(row):
        return {k: row[k] for k in ("authorization_version", "edit_token", "library_id")}

    assert client.put(path + "/archive", json=dict(
        operation_id=uid(), library_epoch=client.epoch, expected_revision="1", value=True,
        **scope(created),
    )).is_success
    archived = client.get(path).json()["data"]
    assert archived["archived_at"]
    if operation == "upload":
        route, token = "/uploads", "edit_token"
        body = dict(note_id=created["id"], writer_id=uid(), category="image", file_name="图片.png",
                    declared_mime="image/png", expected_bytes=4, **scope(archived))
    else:
        route, token = "/templates", "note_token"
        proof = client.get("/api/v1/templates").json()["data"]["proof"]
        body = dict(action="apply", kind="note", title="模板", body="追加", note_id=created["id"],
                    note_token=archived["edit_token"], note_revision=archived["revision"],
                    expected_revision=proof["revision"], **scope(proof))
    stale = post(client, route, **{**body, token: created["edit_token"]})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "EDIT_TOKEN_INVALID"
    body["operation_id"] = uid()
    result = post(client, route, **body)
    assert result.status_code == 200
    assert post(client, route, **body).json()["data"] == result.json()["data"]
    current = client.get(path).json()["data"]
    assert current["archived_at"] == archived["archived_at"]
    assert current["markdown"] == ("原稿" if operation == "upload" else "原稿\n\n追加")


@pytest.mark.parametrize("pad", ["", "   "])
def test_creation_receipt_matches_stored_note_and_links_even_with_padded_folder_id(
    client, db, monkeypatch, sql_calls, pad,
):
    from app.modules.catalog.schema import note_tags
    from app.modules.notes import service

    inbox = post(client, "/notes", title="目录").json()["data"]
    tag = post(client, "/tags", name="保留").json()["data"]["id"]
    lid, nid = inbox["library_id"], uid()
    with db.engine.begin() as conn:
        conn.execute(note_tags.insert(), [
            dict(library_id=lid, note_id=nid, tag_id=tid) for tid in [tag, uid()]
        ])
    monkeypatch.setattr(service, "uid", lambda: nid)
    args = dict(operation_id=uid(), folder_id=inbox["folder_id"] + pad,
                title="  标题⭐  ", markdown="行尾 \r\n\r\n- [ ] 任务🌗\n")
    sql_calls.clear()
    row = post(client, "/notes", **args).json()["data"]
    reads = [q for q in sql_calls if q.startswith("SELECT")]
    later = client.get("/api/v1/notes/" + nid).json()["data"]
    assert row == later and list(row) == list(later)
    assert row["folder_id"] == inbox["folder_id"] and row["manual_folder"] == bool(pad)
    assert row["title"] == "标题⭐" and row["markdown"] == args["markdown"]
    assert row["event_id"] and row["tag_ids"] == [tag]
    replay = post(client, "/notes", **args)
    assert replay.headers["x-operation-replayed"] == "true" and replay.json()["data"] == row
    assert not any("FROM notes " in " ".join(q.split()) or "FROM business_events " in " ".join(q.split())
                   for q in reads)


def test_save_history_delete(client, db):
    c = client
    n = post(c, "/notes", title="原文", markdown="A\r\n  ").json()["data"]
    id = n["id"]
    writer = uid()

    origins = {}

    def save(seq, body, manual=True, op=None):
        row = origins.setdefault(op or uid(), c.get(f"/api/v1/notes/{id}").json().get("data", n))
        return c.put(
            "/api/v1/notes/" + id + "/content",
            json={
                "operation_id": op or uid(),
                "library_epoch": c.epoch,
                "writer_id": writer,
                "client_seq": str(seq),
                "library_id": row["library_id"],
                "edit_token": row["edit_token"],
                "base_content_hash": row["content_hash"],
                "base_revision": row["revision"],
                "save_kind": "manual" if manual else "auto",
                "title": "原文",
                "markdown": body,
            },
        )

    op = uid()
    from unittest.mock import patch
    from app.modules.notes.document_parser import parser

    with patch.object(parser, "parse", wraps=parser.parse) as parsed:
        first = save(1, "A", op=op)
        assert first.status_code == 200
        replay = save(1, "A", op=op)
        assert replay.headers["x-operation-replayed"] == "true"
        parsed.assert_not_called()
    receipt = first.json()["data"]
    assert replay.json()["data"] == receipt
    current = c.get(f"/api/v1/notes/{id}").json()["data"]
    assert current["markdown"] == "A" and current["revision"] == "2"
    assert receipt == {
        **{k: current[k] for k in (
            "id", "library_id", "library_epoch", "authorization_version", "revision",
            "state_hash", "edit_token", "property_fields", "content_hash"
        )},
        "note_id": id, "accepted_client_seq": "1", "writer_id": writer, "operation_id": op,
        "saved_at": receipt["saved_at"], "snapshot_created": True,
        "snapshot_id": c.get(f"/api/v1/notes/{id}/versions").json()["data"]["items"][0]["id"],
        "overwrote_newer_revision": False,
    }
    assert receipt["saved_at"].endswith("Z")
    assert save(1, "B", op=op).status_code == 409
    assert save(0, "old").status_code == 409
    assert save(2, "B").status_code == 200
    assert save(3, "A").status_code == 200
    assert len(c.get(f"/api/v1/notes/{id}/versions").json()["data"]["items"]) == 3
    assert save(4, "A").json()["data"]["snapshot_created"] is False
    assert save(5, "B", False).status_code == 200
    p = post(c, "/deletion-previews", target_type="note", target_id=id).json()["data"][
        "preview_token"
    ]
    assert save(6, "changed", False).status_code == 200
    assert post(c, "/deletions", preview_token=p).status_code == 409
    p = post(c, "/deletion-previews", target_type="note", target_id=id).json()["data"][
        "preview_token"
    ]
    assert post(c, "/deletions", preview_token=p).status_code == 200
    assert save(7, "resurrect").status_code == 410
    assert run_once(db)
    assert c.get("/api/v1/notes/" + id).status_code == 410


def test_internal_links_and_todos_are_independent_and_share_a_single_parse():
    from unittest.mock import patch
    from app.modules.notes.document_parser import Markdown, linked_assets, parser

    nid, aid = uid(), uid()
    bodies = (
        ("001 [疑问] <变量> [文](https://example.org/42)", 0, set(), set(), []),
        ("~~~\n[读](https://example.org)\n~~~", 0, set(), set(), []),
        ("- [x] 网上读 [文](https://example.org/42)", 1, set(), set(), [True]),
        (f"> [ ] [见](n&#111;te&#58;{nid})", 1, {nid}, set(), [False]),
        (f"[文][书]\r\n\r\n[书]: <a&#115;set:{aid}>", 1, set(), {aid}, []),
        (f"- [X] <note:{nid}> ![图](asset:{aid})", 1, {nid}, {aid}, [True]),
    )
    for body, count, notes, attachments, checked in bodies:
        with patch.object(parser, "parse", wraps=parser.parse) as parsed:
            text = Markdown(body)
            assert text.assets == attachments
            doc = text.document(with_todos=True)
            assert doc.note_ids == notes and doc.asset_ids == attachments
            assert [item["checked"] for item in doc.todos] == checked
            assert parsed.call_count == count
        assert linked_assets(body) == attachments


def test_save_parses_marked_content_once_across_replay(client):
    from unittest.mock import patch
    from app.modules.notes.document_parser import parser

    c = client
    note = post(c, "/notes", title="原文").json()["data"]
    path = "/api/v1/notes/" + note["id"]
    row = c.get(path).json()["data"]
    source = "- [ ] 见 [笔记](note:" + uid() + ")"
    payload = dict(operation_id=uid(), library_id=row["library_id"], library_epoch=c.epoch,
                   writer_id=uid(), client_seq="1", edit_token=row["edit_token"],
                   base_content_hash=row["content_hash"], base_revision=row["revision"],
                   save_kind="manual", title="原文", markdown=source)
    with patch.object(parser, "parse", wraps=parser.parse) as parsed:
        saved = c.put(path + "/content", json=payload)
        assert saved.status_code == 200
        parsed.assert_called_once_with(source)
        replay = c.put(path + "/content", json=payload)
        parsed.assert_called_once_with(source)
    assert replay.headers["x-operation-replayed"] == "true"
    assert replay.json()["data"] == saved.json()["data"]
    assert c.get(path).json()["data"]["markdown"] == source


def test_move_keeps_internal_paths_and_replaces_ancestors_on_every_branch(client, db):
    from sqlalchemy import select
    from app.modules.catalog.schema import closure, folders

    roots = {s["code"]: s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]}

    def add(parent, name):
        return post(client, "/folders", parent_id=parent, name=name).json()["data"]["id"]

    base = add(roots["work"], "原位置")
    group = add(base, "资料")
    branch = add(group, "一")
    leaf = add(branch, "末尾")
    sibling = add(group, "二")
    target = add(roots["study"], "新位置")
    other = add(target, "独立")
    parents = {base: roots["work"], group: base, branch: group, leaf: branch,
               sibling: group, target: roots["study"], other: target}

    def check():
        with db.engine.connect() as conn:
            sections = dict(conn.execute(select(folders.c.id, folders.c.section_id)).all())
            paths = set(conn.execute(select(closure.c.ancestor_id, closure.c.descendant_id, closure.c.depth)))
        expected = set()
        for child in {*parents, *roots.values()}:
            depth, current = 0, child
            while current:
                assert sections[child] == sections[current]
                expected.add((current, child, depth))
                current = parents.get(current)
                depth += 1
        assert paths == expected

    check()
    move = f"/folders/{group}/move"
    tree = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    args = dict(expected_revision="1", expected_tree_revision=tree)
    assert post(client, move, target_parent_id=leaf, **args).status_code == 409
    check()
    result = post(client, move, target_parent_id=target, **args).json()["data"]
    parents[group] = target
    check()
    assert post(client, move, target_parent_id=base, **args).status_code == 409
    assert post(client, move, target_parent_id=base, expected_revision=result["revision"],
                expected_tree_revision=result["tree_revision"]).is_success
    parents[group] = base
    check()


@pytest.mark.parametrize(("source_suffix", "target_suffix"), [("", " "), ("  ", ""), ("", "")])
def test_self_move_matches_stored_folder_id(client, source_suffix, target_suffix):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="资料").json()["data"]["id"]
    path = f"/api/v1/folders/{folder}/path"
    before = client.get(path).json()["data"]
    tree = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    response = post(client, f"/folders/{folder}{source_suffix}/move",
                    target_parent_id=folder + target_suffix,
                    expected_revision="1", expected_tree_revision=tree)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "FOLDER_CYCLE"
    assert client.get(path).json()["data"] == before
    assert client.get("/api/v1/bootstrap").json()["data"]["tree_revision"] == tree


def test_tree_cycle_and_inbox(client):
    c = client
    roots = c.get("/api/v1/sections").json()["data"]["items"]
    root = roots[0]["root_folder_id"]
    a = post(c, "/folders", parent_id=root, name="A").json()["data"]["id"]
    b = post(c, "/folders", parent_id=a, name="B").json()["data"]["id"]
    assert post(c, "/folders", parent_id=root, name=" a ").status_code == 409
    tree = c.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    assert (
        post(
            c,
            f"/folders/{a}/move",
            target_parent_id=b,
            expected_revision="1",
            expected_tree_revision=tree,
        ).status_code
        == 409
    )
    id = post(c, "/notes").json()["data"]["id"]
    assert (
        c.put(
            "/api/v1/notes/" + id + "/favorite",
            json={
                "operation_id": uid(),
                "library_epoch": c.epoch,
                **{k: c.get(f"/api/v1/notes/{id}").json()["data"][k] for k in ("library_id", "edit_token")},
                "expected_revision": "1",
                "value": True,
            },
        ).status_code
        == 422
    )


def test_deep_tree_and_history_restore_preserves_location(client, sql_calls):
    c = client
    roots = c.get("/api/v1/sections").json()["data"]["items"]
    root = next(r["root_folder_id"] for r in roots if r["code"] == "work")
    target = root
    for level in range(8):
        target = post(c, "/folders", parent_id=target, name=f"深层{level}").json()["data"]["id"]
    path = c.get(f"/api/v1/folders/{target}/path").json()["data"]["items"]
    assert len(path) == 9 and path[-1]["name"] == "深层7"
    n = post(c, "/notes", title="原始标题", markdown="原始正文", folder_id=target).json()["data"]
    id = n["id"]

    def put(suffix, **fields):
        row = c.get(f"/api/v1/notes/{id}").json()["data"]
        fields.update(library_id=row["library_id"], edit_token=row["edit_token"])
        if suffix == "content":
            fields["base_content_hash"] = row["content_hash"]
        return c.put(
            f"/api/v1/notes/{id}/" + suffix,
            json={"operation_id": uid(), "library_epoch": c.epoch, **fields},
        )

    writer = uid()
    assert (
        put(
            "content",
            writer_id=writer,
            client_seq="1",
            base_revision="1",
            save_kind="manual",
            title="检查点",
            markdown="保留原文\r\n",
        ).status_code
        == 200
    )
    version = c.get(f"/api/v1/notes/{id}/versions").json()["data"]["items"][0]
    current = c.get(f"/api/v1/notes/{id}").json()["data"]
    assert (
        c.patch(f"/api/v1/notes/{id}/metadata", json=dict(
            operation_id=uid(), library_epoch=c.epoch, library_id=current["library_id"],
            edit_token=current["edit_token"], expected_revision=current["revision"],
            expected_tree_revision=current["tree_revision"], target_folder_id=root,
        )).status_code
        == 200
    )
    current = c.get(f"/api/v1/notes/{id}").json()["data"]
    assert put("favorite", expected_revision=current["revision"], value=True).status_code == 200
    current = c.get(f"/api/v1/notes/{id}").json()["data"]
    assert (
        put(
            "content",
            writer_id=writer,
            client_seq="2",
            base_revision=current["revision"],
            save_kind="auto",
            title="后续",
            markdown="后续正文",
        ).status_code
        == 200
    )
    current = c.get(f"/api/v1/notes/{id}").json()["data"]
    body = dict(library_id=current["library_id"], edit_token=current["edit_token"],
                version_id=version["id"], current_revision=current["revision"])
    token = post(c, f"/notes/{id}/restore-preview", **body).json()["data"]["preview_token"]
    sql_calls.clear()
    reply = post(c, f"/notes/{id}/restore", preview_token=token, **body)
    assert reply.status_code == 200
    assert sum("FROM note_tags" in sql for sql in sql_calls) == 1
    restored = c.get(f"/api/v1/notes/{id}").json()["data"]
    assert reply.json()["data"] == {**restored, "snapshot_id": reply.json()["data"]["snapshot_id"]}
    assert restored["folder_id"] == root and restored["is_favorite"]
    assert restored["title"] == "检查点" and restored["markdown"] == "保留原文\r\n"
