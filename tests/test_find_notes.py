from unittest.mock import patch

from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

from app.core.types import uid
from app.infrastructure.schema import jobs
from app.modules.search.schema import documents
from test_notes import post
from test_note_lifecycle import recycle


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
    with patch("app.modules.search.service.path", side_effect=OperationalError("q", {}, Exception())):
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
    from test_note_recovery import scope
    assert client.patch(url+"/metadata", json=dict(scope(target), expected_revision="1",
                        operation_id=uid(), title="新题")).status_code == 200
    rows = lambda: client.get(url+"/backlinks").json()["data"]["items"]
    row, = rows()
    assert row["id"] == source["id"] and row["count"] == 2
    assert row["locations"][0]["line"] == 3 and row["locations"][0]["heading"] == "小节"
    assert recycle(client, "note", source["id"], "1").status_code == 200
    assert not rows()
    assert post(client, "/trash/note/"+source["id"]+"/restore", expected_revision="2").status_code == 200
    assert rows()[0]["count"] == 2
