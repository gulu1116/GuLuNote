from api_client import edit_scope as scope, post
from trash_commands import recycle, restore_group


def test_navigation_and_sync_return_same_library_and_exact_tag_revisions(client, db):
    from api_client import bootstrap, get
    from app.core.types import name_parts, uid
    from app.modules.catalog.schema import sections, tags

    boot = bootstrap(client)
    lid = boot["library_id"]
    other = uid()
    revision = 2**53 + 1
    expected = []
    with db.engine.begin() as conn:
        conn.execute(sections.insert().values(
            id=uid(), library_id=other, code="work", root_folder_id=uid(),
        ))
        for library, value in [(lid, "Zulu"), (lid, "标签"), (other, "保密")]:
            name, key, hashed = name_parts(value)
            tag = dict(id=uid(), library_id=library, name=name, name_key=key,
                       name_key_hash=hashed, revision=revision)
            conn.execute(tags.insert().values(**tag))
            if library == lid:
                expected.append(dict(tag, revision=str(revision)))
            revision += 1
    assert get(client, "/api/v1/sections")["items"] == bootstrap(client)["sections"] == boot["sections"]
    listing = get(client, "/api/v1/tags")["items"]
    assert sorted(listing, key=lambda row: row["name"]) == expected
    for query in ("", "?partial=true", "?partial=true&path_id=" + boot["sections"][0]["root_folder_id"]):
        assert get(client, "/api/v1/sync/catalog" + query)["tags"] == listing


def test_fixed_watermark(client):
    c = client
    post(c, "/notes", title="A")
    first = c.get("/api/v1/sync/changes?limit=1").json()["data"]
    post(c, "/notes", title="B")
    r = c.get(
        "/api/v1/sync/changes",
        params={"cursor": first["next_cursor"], "window_token": first["window_token"]},
    ).json()["data"]
    assert not r["items"] and r["safe_watermark"] == first["safe_watermark"]
    new = c.get("/api/v1/sync/changes", params={"cursor": r["next_cursor"]}).json()["data"]
    assert len(new["items"]) == 1
    assert c.get("/api/v1/sync/changes?cursor=invalid").status_code == 422


def test_bulk_snapshot_excludes_deleted(client):
    c = client
    n = post(c, "/notes", title="批量原文", markdown="保留\r\n").json()["data"]["id"]
    result = c.get("/api/v1/sync/note-bundles", params={"note_ids": n})
    assert result.status_code == 200
    assert result.json()["data"]["notes"][0]["markdown"] == "保留\r\n"
    p = post(c, "/deletion-previews", target_type="note", target_id=n).json()["data"]
    assert post(c, "/deletions", preview_token=p["preview_token"]).status_code == 200
    assert c.get("/api/v1/sync/note-bundles", params={"note_ids": n}).json()["data"]["notes"] == []


def test_entity_page_preserves_client_keys_and_reports_deleted_sources(client, sql_calls):
    from app.core.types import uid

    active, deleted = [
        post(client, "/notes", title=name, markdown="完整正文").json()["data"]
        for name in ("甲", "乙")
    ]
    ticket = post(client, "/deletion-previews", target_type="note", target_id=deleted["id"])
    assert post(client, "/deletions", preview_token=ticket.json()["data"]["preview_token"]).is_success
    nid = active["id"]
    ids = ["", nid, nid + " ", deleted["id"], *[uid() for _ in range(96)]]
    url = "/api/v1/sync/entities"
    assert client.get(url, params={"note_ids": ",".join([*ids, uid()])}).status_code == 422
    sql_calls.clear()
    result = client.get(url, params={"note_ids": ",".join([*reversed(ids), nid])})
    assert result.json()["data"]["items"] == [
        {"id": key, "state": "active", "revision": active["revision"]}
        if key in (nid, nid + " ") else {"id": key, "state": "deleted"}
        for key in sorted(ids)
    ]
    assert len(sql_calls) <= 2
    assert not any("notes.markdown" in query for query in sql_calls)


def test_visible_tag_names_keep_display_order_and_raw_links_stay_in_the_edit_proof(client, db, sql_calls):
    from app.core.types import name_parts, uid
    from app.modules.catalog.schema import note_tags, tags

    row = post(client, "/notes", title="TagOrdering").json()["data"]
    nid, lid = row["id"], row["library_id"]
    first, last = sorted((uid(), uid()))
    with db.engine.begin() as conn:
        for tid, label in ((first, "Zulu"), (last, "Alpha")):
            name, key, hashed = name_parts(label, 128)
            conn.execute(tags.insert().values(
                id=tid, library_id=lid, name=name, name_key=key, name_key_hash=hashed, revision=1,
            ))
            conn.execute(note_tags.insert().values(note_id=nid, tag_id=tid, library_id=lid))
    path = "/api/v1/notes/" + nid
    detail = client.get(path).json()["data"]
    assert detail["tags"] == ["Zulu", "Alpha"]
    assert detail["tag_ids"] == [first, last]
    with db.engine.begin() as conn:
        conn.execute(note_tags.insert().values(note_id=nid, tag_id=uid(), library_id=lid))
    after = client.get(path).json()["data"]
    assert after["state_hash"] != detail["state_hash"]
    assert after["tags"] == detail["tags"]
    bundle = client.get("/api/v1/sync/note-bundles", params={"note_ids": nid}).json()["data"]
    note, = bundle["notes"]
    assert note["edit_token"] == after["edit_token"]
    assert dict(zip(note["tag_ids"], note["tags"], strict=True)) == {first: "Zulu", last: "Alpha"}
    assert client.get("/api/v1/notes?home=true").json()["data"]["recent"][0]["tags"] == ["Alpha", "Zulu"]
    assert client.get("/api/v1/search?q=TagOrdering").json()["data"]["items"][0]["tags"] == ["Alpha", "Zulu"]
    assert set(client.get("/api/v1/notes").json()["data"]["items"][0]["tags"]) == {"Alpha", "Zulu"}
    with db.engine.begin() as conn:
        conn.execute(note_tags.update().where(note_tags.c.tag_id == first).values(library_id=uid()))
        conn.execute(tags.update().where(tags.c.id == last).values(library_id=uid()))
    sql_calls.clear()
    current = client.get(path).json()["data"]
    assert current["tags"] == ["Zulu"] and current["tag_ids"] == [first]
    assert current["state_hash"] != after["state_hash"]
    assert sum("FROM note_tags" in sql for sql in sql_calls) == 1
    synced, = client.get("/api/v1/sync/note-bundles", params={"note_ids": nid}).json()["data"]["notes"]
    assert current["edit_token"] == synced["edit_token"]
    sql_calls.clear()
    assert client.get(path + "/structure").is_success
    assert sum("FROM note_tags" in sql for sql in sql_calls) == 1
    sql_calls.clear()
    changed = client.patch(path + "/metadata", json=dict(
        **scope(current), operation_id=uid(), expected_revision=current["revision"], new_tag_names=["甲"],
    )).json()["data"]
    assert sum("FROM note_tags" in sql for sql in sql_calls) == 2
    assert set(changed["tags"]) == {"Zulu", "甲"}
    assert changed == client.get(path).json()["data"]



def test_empty_note_pages_do_not_fetch_related_rows(client, sql_calls):
    from app.core.types import uid

    sql_calls.clear()
    url = "/api/v1/sync/note-bundles"
    data = client.get(url, params={"note_ids": uid()}).json()["data"]
    assert data == {"notes": [], "versions": [], "assets": []}
    assert len(sql_calls) <= 2

    sql_calls.clear()
    assert client.get("/api/v1/notes").json()["data"]["items"] == []
    assert len(sql_calls) <= 3

    sql_calls.clear()
    home = client.get("/api/v1/notes?home=true").json()["data"]
    assert home["recent"] == home["pinned"] == []
    assert home["totals"] == {"recent": 0, "pinned": 0, "inbox": 0}
    assert len(sql_calls) <= 4


def test_batch_edit_proofs_keep_each_notes_tag_scope(client, sql_calls):
    from app.core.types import uid

    ids = []
    expected = {}
    for i in range(12):
        n = post(client, "/notes", title=str(i)).json()["data"]
        url = "/api/v1/notes/" + n["id"]
        if i % 3:
            changed = client.patch(url + "/metadata", json=dict(
                operation_id=uid(), library_id=n["library_id"], library_epoch=client.epoch,
                edit_token=n["edit_token"], expected_revision="1",
                new_tag_names=["共用", str(i)],
            ))
            assert changed.status_code == 200
        ids.append(n["id"])
        sql_calls.clear()
        expected[n["id"]] = client.get(url).json()["data"]
        assert sum("FROM library_heads" in s for s in sql_calls) == 1

    def query_count(subset):
        sql_calls.clear()
        page = client.get("/api/v1/sync/note-bundles", params={"note_ids": ",".join(subset)})
        rows = page.json()["data"]["notes"]
        assert {r["id"] for r in rows} == set(subset)
        for row in rows:
            detail = expected[row["id"]]
            for k in ("state_hash", "edit_token", "authorization_version", "revision", "tree_revision"):
                assert row[k] == detail[k]
            assert sorted(zip(row["tag_ids"], row["tags"])) == sorted(zip(detail["tag_ids"], detail["tags"]))
        assert sum("library_heads.authorization_version" in s for s in sql_calls) == 1
        assert sum("FROM library_heads" in s for s in sql_calls) == 1
        return len(sql_calls)

    assert query_count(ids[:1]) == query_count(ids)


def test_catalog_watermark(client):
    post(client, "/notes", title="before")
    start = client.get("/api/v1/sync/catalog").json()["data"]["start_cursor"]
    added = post(client, "/notes", title="after").json()["data"]["id"]
    path = "/api/v1/sync/changes"
    window = client.get(path, params={"cursor": start}).json()["data"]
    assert [row["entity_id"] for row in window["items"]] == [added]
    assert client.get(path, params={"cursor": window["window_token"]}).status_code == 422
    assert client.get(path, params={"window_token": start}).status_code == 409


def test_two_note_window_and_pin_revision(client):
    from app.core.types import uid
    a, b = [post(client,"/notes",title=name,markdown=name).json()["data"] for name in ("A","B")]
    start = client.get("/api/v1/sync/catalog?partial=true").json()["data"]["start_cursor"]
    def pin(row,value):
        return client.put("/api/v1/notes/"+row["id"]+"/pin",json=dict(
            scope(row), operation_id=uid(), expected_revision=row["revision"], value=value)).json()["data"]
    for item in (a,b):
        assert pin(item,True)["revision"]=="2"
    def window(cursor):
        return client.get("/api/v1/sync/changes", params={"cursor":cursor}).json()["data"]
    changes = window(start)
    assert {event["entity_id"] for event in changes["items"]} == {a["id"],b["id"]}
    def bundle(*ids):
        response = client.get("/api/v1/sync/note-bundles",params=dict(
            note_ids=",".join(ids),include_versions="false")).json()["data"]
        return {n["id"]:n for n in response["notes"]}
    older = bundle(a["id"],b["id"])
    for item in (a,b):
        changed = older[item["id"]]
        assert changed["is_pinned"] and changed["revision"]=="2"
        assert item["content_hash"]==changed["content_hash"]
        assert item["edit_token"]!=changed["edit_token"]
    assert not window(changes["next_cursor"])["items"]
    latest = pin(older[a["id"]],False)
    assert bundle(a["id"])[a["id"]]["revision"]==latest["revision"]=="3"
    assert [c["entity_id"] for c in window(changes["next_cursor"])["items"]]==[a["id"]]


def test_moved_parent_recovery_window(client, db):
    from app.core.types import uid
    from app.infrastructure.schema import events
    from sqlalchemy import select
    roots = {s["code"]:s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]}
    folder = post(client,"/folders",parent_id=roots["work"],name=uid()).json()["data"]["id"]
    nested = post(client,"/folders",parent_id=folder,name=uid()).json()["data"]["id"]
    note = post(client,"/notes",folder_id=nested,title="inside",markdown="last").json()["data"]
    assert recycle(client,"folder",folder,"1").status_code==200
    start=client.get("/api/v1/sync/catalog?partial=true").json()["data"]["start_cursor"]
    assert restore_group(client, "folder", folder, "2", target_folder_id=roots["study"]).status_code == 200
    window=client.get("/api/v1/sync/changes",params={"cursor":start}).json()["data"]
    notifications=[c["revision"] for c in window["items"] if c["entity_id"]==note["id"]]
    result=client.get("/api/v1/sync/note-bundles",params={"note_ids":note["id"]}).json()["data"]["notes"][0]
    with db.engine.connect() as c:
        stored=c.scalar(select(events.c.after_revision).where(events.c.entity_id==note["id"], events.c.action=="recover"))
    print("parent recovery", notifications,stored,result["revision"])
    assert notifications==[result["revision"]]==[str(stored)]
    assert result["markdown"]=="last"
