from datetime import date
from test_notes import post
from app.modules.tasks.service import in_view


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
