from datetime import date
from test_notes import post
from app.modules.tasks.service import in_view


def test_creation_time_filter_uses_creation_not_last_edit(client, db):
    from datetime import datetime
    from sqlalchemy import update
    from app.modules.notes.schema import notes

    old = post(client, "/notes", title="时间过滤旧笔记").json()["data"]["id"]
    new = post(client, "/notes", title="时间过滤新笔记").json()["data"]["id"]
    with db.engine.begin() as connection:
        connection.execute(
            update(notes).where(notes.c.id == old).values(created_at=datetime(2020, 1, 1))
        )
    result = client.get(
        "/api/v1/search", params={"q": "时间过滤", "created_since": "2025-01-01T08:00:00+08:00"}
    ).json()["data"]["items"]
    assert [row["note_id"] for row in result] == [new]


def test_symbols_and_scope(client):
    c = client
    a = post(c, "/notes", title="C++ run_id 上传失败", markdown="HTTP 500 100% !").json()["data"][
        "id"
    ]
    post(c, "/notes", title="C runXid 上传成功")
    for q in ["C++", "run_id", "失败", "100%", "!"]:
        r = c.get("/api/v1/search", params={"q": q})
        assert r.status_code == 200
        assert [x["id"] for x in r.json()["data"]["items"]] == [a]


def test_calendar(client):
    c = client
    bad = post(c, "/tasks", title="bad", plan_kind="week", plan_start="2026-10-23")
    assert bad.status_code == 422
    r = post(
        c,
        "/tasks",
        title="cross month",
        plan_kind="week",
        plan_start="2026-09-28",
        due_date="2026-11-01",
    )
    assert r.status_code == 200
    rows = c.get("/api/v1/tasks?view=month&anchor_date=2026-10-23").json()["data"]["items"]
    assert len(rows) == 1
    assert rows[0]["due_date"] == "2026-11-01"
    assert not in_view({"plan_kind": "none", "plan_start": None}, "day", date(2026, 10, 23))
    assert in_view(
        {"plan_kind": "day", "plan_start": date(2024, 2, 29)}, "month", date(2024, 2, 10)
    )


def test_attachment_filename_filters_cursor_and_detach(client):
    from test_review_regressions import upload

    first = post(client, "/notes", title="第一篇").json()["data"]["id"]
    second = post(client, "/notes", title="第二篇").json()["data"]["id"]
    aid = upload(client, first)
    upload(client, second)
    # Filename is indexed, file contents are not.
    assert {n["id"] for n in client.get("/api/v1/search?q=a.txt").json()["data"]["items"]} == {
        first,
        second,
    }
    assert not client.get("/api/v1/search?q=data").json()["data"]["items"]
    page = client.get("/api/v1/search", params={"q": "a.txt", "limit": 1}).json()["data"]
    assert page["has_more"] and page["next_cursor"]
    assert (
        post(client, f"/notes/{first}/assets/{aid}/detach", expected_revision="1").status_code
        == 200
    )
    stale = client.get(
        "/api/v1/search", params={"q": "a.txt", "limit": 1, "cursor": page["next_cursor"]}
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "SEARCH_CHANGED"
    assert [n["id"] for n in client.get("/api/v1/search?q=a.txt").json()["data"]["items"]] == [
        second
    ]
    assert not client.get(
        "/api/v1/search", params={"updated_since": "9999-01-01T00:00:00Z"}
    ).json()["data"]["items"]
    assert client.get("/api/v1/search?sort=invalid").status_code == 422


def test_invalid_timezone_is_validation_error(client):
    from app.core.types import uid

    for zone in ["../etc", "/etc/passwd", ""]:
        response = client.put(
            "/api/v1/settings/timezone",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "0",
                "value": zone,
            },
        )
        assert response.status_code == 422


def test_search_does_not_hide_database_failures(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from app.modules.search import service

    post(client, "/notes", title="测试异常")

    def failed_path(*args):
        raise OperationalError("synthetic", {}, Exception("unavailable"))

    monkeypatch.setattr(service, "paths_for", failed_path)
    assert client.get("/api/v1/search?q=测试异常").status_code == 503


def test_deadline_only_and_long_term_goals_are_visible_in_date_views(client):
    due = post(client, "/tasks", title="仅截止日期", due_date="2027-01-01").json()["data"]
    goal = post(
        client,
        "/tasks",
        title="年度目标本周截止",
        plan_kind="year",
        plan_start="2026-01-01",
        due_date="2027-01-02",
    ).json()["data"]
    for view in ("week", "month", "year"):
        rows = client.get(f"/api/v1/tasks?view={view}&anchor_date=2027-01-01").json()["data"][
            "items"
        ]
        assert {r["id"] for r in rows} == {due["id"], goal["id"]}
    rows = client.get("/api/v1/tasks?view=day&anchor_date=2027-01-01").json()["data"]["items"]
    assert [r["id"] for r in rows] == [due["id"]]
    assert not client.get("/api/v1/tasks?view=week&anchor_date=2027-01-04").json()["data"]["items"]
