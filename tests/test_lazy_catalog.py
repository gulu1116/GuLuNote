import pytest
from sqlalchemy import update

from app.core.errors import Problem
from app.modules.catalog.schema import folders
from api_client import edit_scope as scope, post
from app.core.types import uid


def test_paged_reads_keep_their_original_missing_head_boundaries(client, db, sql_calls):
    from app.infrastructure.schema import heads

    paths = ("notes", "notes?home=true", "search?title_only=true", "sync/catalog?partial=true")
    for path in paths:
        sql_calls.clear()
        assert client.get("/api/v1/" + path).status_code == 200
        assert sum("FROM libraries" in q or "FROM library_heads" in q for q in sql_calls) == 1
    with db.engine.begin() as conn:
        conn.execute(heads.delete())
    for path in paths:
        result = client.get("/api/v1/" + path)
        assert result.status_code == 503 and result.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert client.get("/api/v1/notes?section_counts=true").status_code == 200
    bad = client.get("/api/v1/notes", params={"note_ids": ",".join(["x"] * 51)})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "INVALID_INPUT"


def test_breadcrumb_checks_keep_first_folder_error_and_reject_deleted_ancestors(client, db):
    from app.modules.catalog.queries import paths_for

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    parent = post(client, "/folders", parent_id=root, name="parent").json()["data"]["id"]
    child = post(client, "/folders", parent_id=parent, name="child").json()["data"]["id"]
    missing = uid()
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        before = paths_for(conn, lid, [child, root, child], unavailable="raise")
        assert [f["id"] for f in before[child]] == [root, parent, child]
        padded = paths_for(conn, lid, iter([child + "  ", root, child]), unavailable="raise")
        assert list(padded) == [child + "  ", root, child]
        assert padded[child] == padded[child + "  "] == before[child]
        conn.execute(update(folders).where(folders.c.id == parent).values(state="trashed"))
        ordered = [child, root + " ", parent, missing, root, child]
        filtered = paths_for(conn, lid, iter(ordered), unavailable="skip")
        assert list(filtered) == [root + " ", root]
        assert filtered[root + " "] == filtered[root] == before[root]
        assert paths_for(conn, lid, [child, missing], unavailable="skip") == {}
        for ids, code in [([root, child, missing], "NOTE_DELETED"), ([missing, child], "NOT_FOUND")]:
            with pytest.raises(Problem) as rejected:
                paths_for(conn, lid, ids, unavailable="raise")
            assert rejected.value.code == code
    assert client.get(f"/api/v1/folders/{child}/path").status_code == 410
    assert client.get(f"/api/v1/folders/{missing}/path").status_code == 404


def test_catalog_and_headers_are_lightweight_and_backlinks_are_authoritative(client):
    first = post(client, "/notes", title="目标", markdown="重要正文" * 1000).json()["data"]
    second = post(client, "/notes", title="引用", markdown=f"[资料](note:{first['id']})").json()[
        "data"
    ]
    post(client, "/notes", title="代码不应构成引用", markdown=f"`[资料](note:{first['id']})`")
    data = client.get("/api/v1/notes").json()["data"]["items"]
    assert all("markdown" not in n and len(n["excerpt"]) <= 320 for n in data)
    catalog = client.get("/api/v1/sync/catalog").json()["data"]
    assert set(catalog) == {"folders", "tags", "assets", "start_cursor", "library_epoch"}
    assert catalog["start_cursor"] and catalog["library_epoch"] == client.epoch
    assert "重要正文" not in str(catalog)
    assert [
        n["id"]
        for n in client.get("/api/v1/notes/" + first["id"] + "/backlinks").json()["data"]["items"]
    ] == [second["id"]]
    assert client.get("/api/v1/bootstrap").json()["data"]["capabilities"]["lazy_notes"]
    assert (
        client.get("/api/v1/sync/note-bundles?note_ids=" + first["id"]).json()["data"]["notes"][0][
            "markdown"
        ]
        == "重要正文" * 1000
    )


def test_note_checks_skip_bodies_and_backlinks_read_all_sources_once(client, sql_calls):
    target = post(client, "/notes", title="目标", markdown="内容" * 4096).json()["data"]["id"]
    ids = [
        post(client, "/notes", title=str(i), markdown=f"[目标](note:{target})").json()["data"]["id"]
        for i in range(10)
    ]
    for view in ("assets", "versions", "ai-state", "analysis"):
        sql_calls.clear()
        assert client.get(f"/api/v1/notes/{target}/{view}").status_code == 200
        assert not any("notes.markdown" in q for q in sql_calls)
    sql_calls.clear()
    assert post(client, "/tasks", title="全部关联", note_ids=ids).status_code == 200
    assert not any("notes.markdown" in q for q in sql_calls)
    assert sum("FROM notes LEFT OUTER JOIN folders" in q for q in sql_calls) == 1
    sql_calls.clear()
    items = client.get(f"/api/v1/notes/{target}/backlinks").json()["data"]["items"]
    assert {row["id"] for row in items} == set(ids)
    assert len(sql_calls) == 4
    assert sum("notes.markdown" in q for q in sql_calls) == 1


def test_header_pagination_is_complete_and_rejects_changed_results(client):
    ids = {
        post(client, "/notes", title=f"第{i}篇", markdown="分页正文").json()["data"]["id"]
        for i in range(23)
    }
    first = client.get("/api/v1/notes?limit=10").json()["data"]
    seen = [n["id"] for n in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        r = client.get("/api/v1/notes", params={"limit": 10, "cursor": cursor}).json()["data"]
        seen += [n["id"] for n in r["items"]]
        cursor = r["next_cursor"]
    assert len(seen) == 23 and set(seen) == ids
    assert (
        client.get("/api/v1/notes", params={"cursor": first["next_cursor"] + "x"}).status_code
        == 422
    )
    changed = client.put(
        "/api/v1/notes/" + seen[0] + "/title",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "1",
            "title": "新标题",
        },
    )
    assert changed.status_code == 409
    path = "/api/v1/notes/"+seen[0]
    original = client.get(path).json()["data"]
    assert client.patch(path+"/metadata", json=dict(scope(original), operation_id=uid(),
                        expected_revision="1", title="新标题")).status_code == 200
    assert (
        client.get("/api/v1/notes", params={"limit": 10, "cursor": first["next_cursor"]}).json()[
            "error"
        ]["code"]
        == "SEARCH_CHANGED"
    )


def test_folder_impact_counts_the_whole_subtree_but_requires_a_visible_parent(client, db, sql_calls):
    from app.core.types import now
    from app.modules.notes.schema import notes

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    parent = post(client, "/folders", parent_id=root, name="父").json()["data"]["id"]
    child = post(client, "/folders", parent_id=parent, name="子").json()["data"]["id"]
    grandchild = post(client, "/folders", parent_id=child, name="孙").json()["data"]["id"]
    _, _, archived, trashed = [
        post(client, "/notes", title="资料", folder_id=fid).json()["data"]["id"]
        for fid in [root, parent, child, grandchild]
    ]
    revision = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == archived).values(archived_at=now()))
        conn.execute(update(notes).where(notes.c.id == trashed).values(state="trashed"))
        conn.execute(update(folders).where(folders.c.id == child).values(state="trashed"))

    def impact(fid):
        return client.get(f"/api/v1/folders/{fid}/impact")

    sql_calls.clear()
    expected = {"tree_revision": revision, "descendants": 2, "notes": 3}
    assert impact(parent).json()["data"] == expected
    assert len(sql_calls) == 2
    assert impact(parent + " ").json()["data"] == expected
    assert impact(child).status_code == impact(grandchild).status_code == 410
    assert impact(uid()).status_code == 404


def test_folder_children_use_the_same_tree_revision_as_their_cursor(client, db):
    from sqlalchemy import event

    from app.core.types import name_parts
    from app.infrastructure.schema import heads

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    parent = post(client, "/folders", parent_id=root, name="父目录").json()["data"]["id"]
    a, b, renamed = sorted(["甲", "乙", "丙"], key=lambda name: name_parts(name)[2])
    first, second = [
        post(client, "/folders", parent_id=parent, name=name).json()["data"]["id"] for name in [a, b]
    ]
    url = f"/api/v1/folders/{parent}/children"
    changed = False

    def reorder_siblings(conn, cursor, query, *args):
        nonlocal changed
        if not changed and "ORDER BY folders.name_key_hash" in query:
            changed = True
            name, key, hashed = name_parts(renamed)
            with db.engine.begin() as writer:
                lid = db.identity(writer)["id"]
                writer.execute(update(folders).where(folders.c.id == first).values(
                    name=name, name_key=key, name_key_hash=hashed, revision=2))
                writer.execute(update(heads).where(heads.c.library_id == lid).values(
                    tree_revision=heads.c.tree_revision + 1))

    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", reorder_siblings)
    try:
        data = client.get(url, params={"limit": 1}).json()["data"]
    finally:
        event.remove(engine, "after_cursor_execute", reorder_siblings)
    assert changed and [row["id"] for row in data["items"]] == [first]
    assert data["has_more"] and data["next_cursor"]
    resumed = client.get(url, params={"limit": 1, "cursor": data["next_cursor"]})
    assert resumed.status_code == 409
    assert resumed.json()["error"]["code"] == "SEARCH_CHANGED"
    assert [row["id"] for row in client.get(url).json()["data"]["items"]] == [second, first]


def test_folder_pages_preserve_cursor_scope_order_and_errors(client, db):
    from sqlalchemy import event, select

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    parent, other = [
        post(client, "/folders", parent_id=root, name=name).json()["data"]["id"]
        for name in ["parent", "other"]
    ]
    ids = [
        post(client, "/folders", parent_id=parent, name=str(i)).json()["data"]["id"]
        for i in range(7)
    ]
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == ids[0]).values(state="trashed"))
        rows = conn.execute(select(folders).where(
            folders.c.parent_id == parent, folders.c.state == "active"
        ).order_by(folders.c.name_key_hash, folders.c.id)).mappings()
        expected = [dict(row, revision=str(row["revision"])) for row in rows]

    def read(folder=parent, **params):
        return client.get(f"/api/v1/folders/{folder}/children", params=params)

    fetched = []

    def capture(conn, cursor, query, *args):
        if "ORDER BY folders.name_key_hash" in query:
            fetched.append(cursor.rowcount)

    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", capture)
    try:
        page = read(limit=2).json()["data"]
        assert page["items"] == expected[:2] and page["has_more"]
        token = page["next_cursor"]
        following = read(limit=3, cursor=token).json()["data"]
        assert following["items"] == expected[2:5] and following["has_more"]
        assert read(limit=3, cursor=following["next_cursor"]).json()["data"] == {
            "items": expected[5:], "has_more": False, "next_cursor": None,
        }
    finally:
        event.remove(engine, "after_cursor_execute", capture)
    assert read(other).json()["data"] == {"items": [], "next_cursor": None, "has_more": False}
    assert read(other, cursor=token).status_code == 409
    assert read(ids[0], limit=0).status_code == 410
    assert read(uid(), cursor="bad").status_code == 404
    assert read(limit=0, cursor="bad").json()["error"]["code"] == "INVALID_INPUT"
    assert read(cursor="bad").json()["error"]["code"] == "INVALID_CURSOR"
    assert read(parent + " ").json()["data"]["items"] == expected
    assert read(parent + " ", cursor=token).status_code == 409
    assert post(client, "/folders", parent_id=parent, name="new").is_success
    assert read(cursor=token).json()["error"]["code"] == "SEARCH_CHANGED"
    assert fetched == [3, 4, 1]


def test_scoped_branches_and_pages(client):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    work = next(s for s in boot["sections"] if s["code"] == "work")
    def folder(parent):
        return post(client,"/folders",name=uid(),parent_id=parent).json()["data"]["id"]
    a = folder(work["root_folder_id"])
    b = folder(a)
    c = folder(b)
    other = folder(work["root_folder_id"])
    hidden = folder(other)
    def catalog(**fields):
        d = client.get("/api/v1/sync/catalog",params=dict(partial=True, **fields)).json()["data"]
        assert not d["assets"] and d["library_epoch"] == boot["library_epoch"]
        return {f["id"] for f in d["folders"]}
    assert catalog() >= {a,other}
    assert not catalog() & {b,c,hidden}
    assert catalog(path_id=b) >= {a,b,c} and hidden not in catalog(path_id=b)
    ids = [post(client,"/notes",folder_id=c,title=t).json()["data"]["id"] for t in ["Z","A"]]
    params = dict(section_id=work["id"],folder_id=c,sort="title",limit=1)
    def page(**args):
        return client.get("/api/v1/notes",params={**params, **args})
    first = page().json()["data"]
    assert first["items"][0]["id"] == ids[1]
    cursor = first["next_cursor"]
    assert page(cursor=cursor).json()["data"]["items"][0]["id"] == ids[0]
    for field,value in [("sort","time"),("section_id",uid()),("tag_id",uid()),("favorite",True)]:
        assert page(cursor=cursor,**{field:value}).status_code == 409
    assert not page(tag_id=uid()).json()["data"]["items"]
    assert not page(favorite=True).json()["data"]["items"]
    assert len(page(folder_id="",under=a,limit=5).json()["data"]["items"]) == 2
    folder(a)
    assert page(cursor=cursor).status_code == 409


def test_header_windows_keep_tie_order_and_skip_only_empty_pins(client, db, sql_calls):
    from api_client import get
    from app.core.types import now
    from app.modules.notes.schema import notes

    path = "/api/v1/notes"
    ids = sorted(post(client, "/notes", title="同名", markdown="星" * 600).json()["data"]["id"]
                 for _ in range(8))
    stamp = now()
    with db.engine.begin() as conn:
        conn.execute(update(notes).values(created_at=stamp, updated_at=stamp, content_updated_at=stamp))

    sql_calls.clear()
    page = get(client, path + "?home=true")
    assert [r["id"] for r in page["recent"]] == ids[::-1][:6] and page["pinned"] == []
    assert sum("notes.markdown" in q for q in sql_calls) == 1
    for sort in ("time", "title", "created"):
        base = f"{path}?limit=4&sort={sort}"
        first = get(client, base)
        last = get(client, base + "&cursor=" + first["next_cursor"])
        rows = first["items"] + last["items"]
        assert [r["id"] for r in rows] == ids and not last["has_more"]
        assert all(row["excerpt"] == "星" * 320 and "markdown" not in row for row in rows)
    direct = get(client, path + "?note_ids=" + ",".join(reversed(ids)))
    assert direct["items"] == rows

    # A dangling section is omitted from totals. The folder and its pin are still visible.
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == ids[0]).values(is_pinned=True))
        conn.execute(update(folders).where(folders.c.id == rows[0]["folder_id"]).values(section_id=uid()))
    assert get(client, path + "?section_counts=true")["counts"] == {}
    page = get(client, path + "?home=true")
    assert page["totals"] == dict(recent=0, pinned=0, inbox=0)
    assert [row["id"] for row in page["pinned"]] == [ids[0]]


def home_snapshot(client,db):
    from datetime import timedelta
    from sqlalchemy import update
    from app.core.types import now
    from app.modules.notes.schema import notes
    boot = client.get("/api/v1/bootstrap").json()["data"]
    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    parent = post(client,"/folders",name="parent",parent_id=root).json()["data"]["id"]
    child = post(client,"/folders",name="hidden",parent_id=parent).json()["data"]["id"]
    rows = [post(client,"/notes",title=f"row {i}",folder_id=child if i<43 else None).json()["data"]
            for i in range(78)]
    # 32 newer archived pins fill the ordinary initial page. Active pins are older.
    stamp = now()
    with db.engine.begin() as c:
        for i,row in enumerate(rows):
            c.execute(update(notes).where(notes.c.id==row["id"]).values(
                archived_at=stamp if i<32 else None, is_pinned=i<41,
                updated_at=stamp+timedelta(seconds=(100 if i<32 else 0)+i//2)))
    def listing(**params):
        return client.get("/api/v1/notes",params=params).json()["data"]
    ordinary=listing(include_archived=True,limit=30)
    truth=listing(limit=100,count=True)
    assert listing(section_counts=True)["counts"] == {"work": 11, "inbox": 35}
    assert client.get("/api/v1/notes?section_counts=true&favorite=true").status_code == 422
    data=listing(home=True)
    assert child not in {f["id"] for f in client.get("/api/v1/sync/catalog?partial=true").json()["data"]["folders"]}
    items = sorted(truth["items"], key=lambda n:n["id"], reverse=True)
    items.sort(key=lambda n:n["updated_at"],reverse=True)
    pins = [n for n in items if n["is_pinned"]]
    items.sort(key=lambda n:(n["content_updated_at"] or n["updated_at"],n["id"]),reverse=True)
    assert data["totals"] == {"recent":truth["total"],"pinned":len(pins),"inbox":35}
    for key, expected in [("recent",items),("pinned",pins)]:
        ids = [n["id"] for n in data[key]]
        print("workbench",key,data["totals"][key],ids)
        assert ids==[n["id"] for n in expected[:6]] and len(ids)==6
        assert all("markdown" not in n for n in data[key])
        assert not set(ids)&{n["id"] for n in ordinary["items"]}
    assert data["pinned"][0]["folder_path"]==["parent","hidden"]
    assert not listing(folder_id=parent,count=True)["total"]
    assert client.get("/api/v1/notes/"+rows[32]["id"]).json()["data"]["id"]==rows[32]["id"]
    return data


def test_home_snapshot(client,db):
    home_snapshot(client,db)
