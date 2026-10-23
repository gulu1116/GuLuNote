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
