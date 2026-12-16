from test_notes import post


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
    from test_notes import post

    c = client
    n = post(c, "/notes", title="批量原文", markdown="保留\r\n").json()["data"]["id"]
    result = c.get("/api/v1/sync/note-bundles", params={"note_ids": n})
    assert result.status_code == 200
    assert result.json()["data"]["notes"][0]["markdown"] == "保留\r\n"
    p = post(c, "/deletion-previews", target_type="note", target_id=n).json()["data"]
    assert post(c, "/deletions", preview_token=p["preview_token"]).status_code == 200
    assert c.get("/api/v1/sync/note-bundles", params={"note_ids": n}).json()["data"]["notes"] == []


def test_catalog_watermark(client):
    post(client, "/notes", title="before")
    start = client.get("/api/v1/sync/catalog").json()["data"]["start_cursor"]
    added = post(client, "/notes", title="after").json()["data"]["id"]
    path = "/api/v1/sync/changes"
    window = client.get(path, params={"cursor": start}).json()["data"]
    assert [row["entity_id"] for row in window["items"]] == [added]
    assert client.get(path, params={"cursor": window["window_token"]}).status_code == 422
    assert client.get(path, params={"window_token": start}).status_code == 409
