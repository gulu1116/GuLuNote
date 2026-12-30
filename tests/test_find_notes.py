from unittest.mock import patch

from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

from app.core.types import uid
from app.infrastructure.schema import jobs
from app.modules.search.schema import documents
from api_client import edit_scope as scope, post
from note_commands import edit
from trash_commands import recycle, restore_group


def test_keyword_pages(client, db):
    q = "机械臂C++foo.barS3"
    first = post(client, "/notes", title=q).json()["data"]
    second = post(client, "/notes", title=q+" test").json()["data"]
    third = post(client, "/notes", markdown="前文\n"+q).json()["data"]
    fourth = post(client, "/notes", title="附件").json()["data"]
    upload = post(client, "/uploads", note_id=fourth["id"], category="attachment",
                  file_name=q+".txt", expected_bytes=4).json()["data"]["upload_id"]
    url = "/api/v1/uploads/"+upload
    headers = {"x-library-epoch": client.epoch, "content-type": "application/octet-stream"}
    assert client.put(url+"/body", content=b"data", headers=headers).status_code == 200
    aid = post(client, "/uploads/"+upload+"/complete").json()["data"]["asset_id"]

    def search(**params):
        return client.get("/api/v1/search", params={"q": q, "limit": 1, **params})

    with db.engine.connect() as c:
        before = c.execute(select(jobs)).all()
    for keyword in ("C++", "foo.bar", "S3", "机械臂"):
        assert first["id"] in [r["id"] for r in search(q=keyword, limit=50).json()["data"]["items"]]
    cursor = None
    for index, note in enumerate((first, second, third, fourth)):
        result = search(**({"cursor": cursor} if cursor else {})).json()["data"]
        row, = result["items"]
        assert row["id"] == note["id"] and row["rank"] == index
        assert "markdown" not in row and "edit_token" not in row and row["path"]
        if index == 2:
            assert row["position"] == 3 and row["reason"] == "body"
        if index == 3:
            assert row["attachments"][0]["asset_id"] == aid and row["reason"] == "attachment"
        cursor = result["next_cursor"]
        if index == 0:
            old = cursor
        assert bool(cursor) == (index < 3)
    assert search(cursor=old, favorite="true").status_code == 409
    assert search(cursor="broken").status_code == 422
    assert search(tag_ids=uid()).status_code == 422
    assert search(scope_kind="section", section_id=uid()).status_code == 422
    with patch("app.modules.search.service.paths_for", side_effect=OperationalError("q", {}, Exception())):
        assert search().status_code == 503
    with db.engine.connect() as c:
        assert before == c.execute(select(jobs)).all()
    assert client.put("/api/v1/notes/"+first["id"]+"/archive", json=dict(
        library_id=first["library_id"], edit_token=first["edit_token"],
        library_epoch=client.epoch, operation_id=uid(), expected_revision="1", value=True)).status_code == 200
    assert search(cursor=old).status_code == 409
    assert recycle(client, "note", second["id"], "1").status_code == 200
    assert search().json()["data"]["items"][0]["id"] == third["id"]
    assert post(client, f"/notes/{fourth['id']}/assets/{aid}/detach", expected_revision="1").status_code == 200
    assert not search().json()["data"]["has_more"]
    with db.engine.begin() as c:
        c.execute(delete(documents).where(documents.c.note_id == third["id"]))
    assert search().json()["error"]["code"] == "INDEX_INCOMPLETE"
    assert search(title_only="true").json()["data"]["items"] == []


def test_backlink_locations(client):
    target = post(client, "/notes", title="原题").json()["data"]
    link = "[旧名](note:"+target["id"]+")"
    source = post(client, "/notes", title="引用", markdown="# 小节\n\n"+link+" "+link+"\n\n`"+link+"`").json()["data"]
    url = "/api/v1/notes/"+target["id"]
    assert client.patch(url+"/metadata", json=dict(scope(target), expected_revision="1",
                        operation_id=uid(), title="新题")).status_code == 200
    def rows():
        return client.get(url+"/backlinks").json()["data"]["items"]

    row, = rows()
    assert row["id"] == source["id"] and row["count"] == 2
    assert row["locations"][0]["line"] == 3 and row["locations"][0]["heading"] == "小节"
    assert recycle(client, "note", source["id"], "1").status_code == 200
    assert not rows()
    assert restore_group(client, "note", source["id"], "2").status_code == 200
    assert rows()[0]["count"] == 2


def test_search_replaces_legacy_excerpts_without_duplicating_content(client, db):
    from app.modules.search.schema import blocks

    note = post(client, "/notes", markdown="旧版索引").json()["data"]
    nid = note["id"]
    with db.engine.begin() as conn:
        conn.execute(blocks.insert().values(
            note_id=nid, block_no=0, anchor="old", raw_excerpt="旧版索引", source_start=0, source_end=4,
        ))
    payload = dict(scope(note), writer_id=uid(), client_seq="1", operation_id=uid(),
                   base_revision="1", base_content_hash=note["content_hash"],
                   save_kind="manual", title="标题", markdown="## 更新\n\n新关键字")
    result = client.put(f"/api/v1/notes/{nid}/content", json=payload)
    assert result.status_code == 200
    with db.engine.connect() as conn:
        assert not conn.scalar(select(blocks.c.note_id).where(blocks.c.note_id == nid))
        indexed = conn.execute(select(documents).where(documents.c.note_id == nid)).one()
        assert indexed.source_revision == 2 and indexed.body_search == payload["markdown"]
        assert indexed.content_hash == result.json()["data"]["content_hash"]
    for term, ids in (("旧版索引", []), ("新关键字", [nid])):
        found = client.get("/api/v1/search", params={"q": term}).json()["data"]
        assert [item["id"] for item in found["items"]] == ids


def test_unchanged_body_rebuilds_missing_and_stale_search_fields(client, db):
    body = "Straße 和 Cafe\u0301"
    note = post(client, "/notes", title="TiTle", markdown=body).json()["data"]
    match = documents.c.note_id == note["id"]
    for revision in (2, 3):
        with db.engine.begin() as conn:
            if revision == 2:
                conn.execute(documents.delete().where(match))
            else:
                conn.execute(documents.update().where(match).values(
                    library_id=uid(), title_search="stale", body_search="wrong",
                    source_revision=44, content_hash="f" * 64, parser_version="0",
                ))
        edit(client, note, body)
        with db.engine.connect() as conn:
            row = conn.execute(select(documents).where(match)).one()
            assert row.library_id == note["library_id"]
            assert (row.title_search, row.body_search) == ("title", "strasse 和 café")
            assert (row.source_revision, row.content_hash, row.parser_version) == (revision, note["content_hash"], "1")


def test_repeated_filters_share_predicates_but_keep_raw_cursor_binding(client, sql_calls):
    tag = post(client, "/tags", name="轨迹").json()["data"]["id"]
    for title in ("月星手札", "月星记录"):
        n = post(client, "/notes", title=title).json()["data"]
        body = dict(scope(n), operation_id=uid(), expected_revision="1", add_tag_ids=[tag])
        client.patch("/api/v1/notes/" + n["id"] + "/metadata", json=body).raise_for_status()
    url = "/api/v1/search"
    params = dict(q="月星", tag_ids=tag, limit=1)
    sql_calls.clear()
    first = client.get(url, params=params).json()["data"]
    queries = sql_calls.copy()
    repeated = dict(q="月星 月星", tag_ids=tag + "," + tag, limit=1)
    sql_calls.clear()
    other = client.get(url, params=repeated).json()["data"]
    assert first["has_more"] and first["items"] == other["items"]
    assert sql_calls == queries
    for raw in (dict(params, q=repeated["q"]), dict(params, tag_ids=repeated["tag_ids"])):
        assert client.get(url, params=dict(raw, cursor=first["next_cursor"])).status_code == 409


def test_filter_pages_keep_unicode_excerpts_and_skip_the_extra_row(client, monkeypatch):
    from app.modules.search import service

    root = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]
                if s["code"] == "work")
    fid = post(client, "/folders", parent_id=root, name="检索范围").json()["data"]["id"]
    body = "🌙e\u0301路线\t" * 1234 + "关键词"
    for title in ("晨光", "晚霞", "海面"):
        post(client, "/notes", title=title, folder_id=fid, markdown=body).raise_for_status()
    projected = []
    public = service.notes.public

    def record(n, *args, **kwargs):
        projected.append(len(n["markdown"]))
        return public(n, *args, **kwargs)

    monkeypatch.setattr(service.notes, "public", record)
    params = dict(q=" \t ", scope_kind="folder", folder_id=fid, limit=2)
    seen = set()
    for more in (True, False):
        data = client.get("/api/v1/search", params=params).json()["data"]
        assert data["has_more"] is more and bool(data["next_cursor"]) is more
        for item in data["items"]:
            assert item["reason"] == "filter" and item["highlight"] is None
            assert item["snippets"] == [{"segments": [{"text": body[:300]}]}]
            assert item["id"] not in seen
            seen.add(item["id"])
        params["cursor"] = data["next_cursor"]
    assert len(seen) == 3
    assert projected == [300, 300, 300]


def test_time_and_filter_seek(client, db):
    from sqlalchemy import event, update
    from app.modules.notes.schema import notes
    from app.core.types import now
    boot = client.get("/api/v1/bootstrap").json()["data"]
    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    rows = [post(client, "/notes", title="needle "+str(i), folder_id=folder).json()["data"]
            for i in range(7)]
    for row in rows[::2]:
        assert client.put("/api/v1/notes/"+row["id"]+"/favorite", json=dict(
            scope(row), operation_id=uid(), expected_revision="1", value=True)).status_code == 200
    with db.engine.begin() as c:
        c.execute(update(notes).where(notes.c.folder_id==folder).values(updated_at=now()))
    def search(**fields):
        return client.get("/api/v1/search",params=dict(scope_kind="folder",folder_id=folder,limit=2,**fields))
    cases = [{}, {"favorite":True},{"sort":"updated_desc","q":"needle"},
             {"sort":"updated_desc","title_only":True,"q":"needle"},{"q":"needle"},
             {"q":"missing","sort":"updated_desc"}]
    errors = []
    def capture(context):
        errors.append(context.original_exception.args[0])
    event.listen(client.app.state.db.engine,"handle_error",capture)
    try:
        codes = [search(**mode).status_code for mode in cases]
        print("filter, favorite, updated, title-time, relevance, empty", codes, "DB errors", errors)
        assert codes == [200] * len(cases)
    finally:
        event.remove(client.app.state.db.engine,"handle_error",capture)
    for mode in cases:
        page = search(**mode).json()["data"]
        found = []
        while True:
            found.extend(item["id"] for item in page["items"])
            if not page["next_cursor"]:
                break
            assert len(found)<=len(rows)
            page = search(**mode, cursor=page["next_cursor"]).json()["data"]
        truth = rows[::2] if mode.get("favorite") else [] if mode.get("q")=="missing" else rows
        assert found == sorted(row["id"] for row in truth)


def test_literal_paths(client):
    root = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"] if s["code"]=="work")
    samples = [("orion's", "orions"), (r"D:\alpha\memo.md", "D:alphamemo.md")]
    results = []
    for term, plain in samples:
        match, decoy = [post(client,"/notes",title=value+" sample",folder_id=root).json()["data"] for value in (term,plain)]
        assert client.put("/api/v1/notes/"+match["id"]+"/favorite",
                          json=dict(scope(match),operation_id=uid(),expected_revision="1",value=True)).status_code == 200
        for q, expected in [(term,match),(plain,decoy)]:
            r = client.get("/api/v1/search",params={"q":q})
            ids = [item["id"] for item in r.json().get("data",{}).get("items",[])]
            print("literal", repr(q), "expected", expected["id"], "actual", r.status_code, ids)
            results.append(r.request.url.params["q"]==q and r.status_code==200 and ids==[expected["id"]])
        r = client.get("/api/v1/search",params={"q":term, "favorite":True,"sort":"updated_desc","title_only":True})
        results.append(r.status_code==200 and [i["id"] for i in r.json()["data"]["items"]]==[match["id"]])
    assert all(results)
    assert client.get("/api/v1/search",params={"q":'"sample'}).status_code==422
    for q in ['"orions sample"', "'orions sample'"]:
        assert len(client.get("/api/v1/search",params={"q":q}).json()["data"]["items"])==1


def test_backlink_locations_match_raw_markdown_after_trimmed_lines_and_expanded_tabs():
    from app.modules.notes.document_parser import locations

    target = uid()
    for prefix, text, row, before in (
        ("> \u3000\r\n> \f\r\n", "> 🎈 ", 3, "[旧名]"),
        ("* 列表\r", "\t", 2, "[旧名]"),
        ("1. 列表\n", "\t\t\t🌟", 2, "[旧名]"),
        ("\n", "\x00前缀", 2, "[名\x00字]"),
    ):
        link = f"{before}(note:{target})"
        raw = text + link + " 与 " + link
        hits = locations(prefix + raw + "\r\n", target)
        assert len(hits) == 2
        for hit, at in zip(hits, (text, text + link + " 与 "), strict=True):
            assert hit["line"] == row
            assert hit["column"] == len(at.encode("utf-16-le")) // 2
            assert hit["match"] == link
            assert link in hit["excerpt"]


def test_multiline_backlink_positions(client):
    target = post(client, "/notes", title="原题").json()["data"]
    url = "/api/v1/notes/"+target["id"]
    from app.modules.notes.document_parser import locations
    auto = "<note:"+target["id"]+">"
    assert locations("before\n"+auto, target["id"])[0]["match"] == auto
    ref = "[旧名][id]"
    prefix = "很长的段落"*90+"😀"
    markdown = ("# 标题\r\n\r\n前一行\r\n"+prefix+ref+" "+ref+"\r\n"
                "`"+ref+"`\r\n\r\n> 嵌套\r\n> "+ref+"\r\n\r\n"
                "~~~md\r\n"+ref+"\r\n~~~\r\n\r\n[id]: note:"+target["id"])
    source = post(client, "/notes", title="引用", markdown=markdown).json()["data"]
    assert client.patch(url+"/metadata", json=dict(scope(target), expected_revision="1",
                        operation_id=uid(), title="新题")).status_code == 200
    row, = client.get(url+"/backlinks").json()["data"]["items"]
    assert row["id"] == source["id"] and row["revision"] == "1" and row["count"] == 3
    positions = row["locations"]
    assert [p["line"] for p in positions] == [4, 4, 8]
    assert [p["column"] for p in positions] == [len(prefix)+1, len(prefix)+len(ref)+2, 2]
    assert all(p["match"] == ref and ref in p["excerpt"] and len(p["excerpt"]) <= 240
               and p["heading"] == "标题" for p in positions)
