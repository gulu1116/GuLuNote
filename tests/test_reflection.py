from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app.core.types import uid, digest
from app.modules.reflection.periods import block_text, locate, span


def test_summary_anchors_are_content_checked():
    text = block_text([("完成", uid(), "正文\n[插入](note:foo)")])
    block = digest(text)
    assert locate("上文\n" + text + "\n手写", block)[0] == "intact"
    assert locate(text + "\n" + text, block)[0] == "edited"
    assert locate(text.replace("正文", "手写"), block)[0] == "edited"
    assert locate("手写", block)[0] == "missing"
    assert span("quarter", date(2026, 12, 17)) == (date(2026, 10, 1), date(2027, 1, 1), "2026-Q4")


def test_one_iso_week_and_protected_updates(client):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    scope = {k: boot[k] for k in ("library_id", "library_epoch", "authorization_version")}
    url = "/api/v1/periods/week/2027-01-01"
    other = "/api/v1/periods/week/2026-12-28"
    assert client.get(url).json()["data"]["label"] == "2026-W53"

    def create(path):
        return client.post(path, json=dict(**scope, operation_id=uid(), action="blank")).json()[
            "data"
        ]

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(create, [url, other])
    assert a == b and a["note_id"]
    info = client.get(url).json()["data"]
    assert info["state"] == "missing"
    cmd = dict(
        **scope,
        operation_id=uid(),
        action="refresh",
        edit_token=info["edit_token"],
        expected_revision=info["revision"],
    )
    assert client.post(url, json=cmd).status_code == 409
    cmd.update(action="insert", operation_id=uid())
    assert client.post(url, json=cmd).json()["data"] == a
    assert client.post(url, json=cmd).headers["X-Operation-Replayed"] == "true"
    assert client.get(url).json()["data"]["state"] == "current"
    cmd.update(action="unbind", operation_id=uid())
    assert client.post(url, json=cmd).status_code == 409


def test_report_period_and_detail_use_identical_task_events(client):
    from test_projects import send
    pid = send(client, "create", title="阅读")["id"]
    target = send(client, "link", id=pid, title="第二章")["target_id"]
    for _ in range(3):
        send(client, "complete", id=target)
    response = client.get("/api/v1/reports")
    assert response.status_code == 200, response.text
    report = response.json()["data"]
    groups = report["groups"]
    assert len(groups["task"]) == 1
    assert groups["task"][0]["complete"] == [report["end"]] * 2
    week = client.get("/api/v1/reports/week").json()["data"]
    assert week["completed"] == {"total": 1, "days": {report["end"]: 1}}
    assert week["edited"] == {"total": 0, "days": {}}
    assert groups["project"][0]["done"] == groups["project"][0]["total"] == 1
    summary = client.get("/api/v1/periods/month/" + report["end"]).json()["data"]
    assert summary["items"] == [["完成", target, "第二章"]]
    assert client.get("/api/v1/reports?end=9999-12-31").status_code == 422


def test_week_counts_unique_visible_notes_across_new_year(client, db, monkeypatch):
    from datetime import datetime
    from app.infrastructure.uow import locked_tx
    from app.modules.reflection import reports
    from app.modules.workspace_settings import store
    from test_notes import post

    note = post(client, "/notes", title="跨年笔记").json()["data"]["id"]
    # UTC 的周日 16:00 已是此测试库（东八区）的周一。
    monkeypatch.setattr(reports, "now", lambda: datetime(2027, 1, 1, 1))
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        for i, at in enumerate([
            datetime(2026, 12, 27, 15, 59),
            datetime(2026, 12, 27, 16),
            datetime(2026, 12, 28, 3),
            datetime(2027, 1, 1),
        ]):
            tx.event("note", note, "save", None, None, item=i, at=at)
        tx.event("note", uid(), "save", None, None, at=at)
    week = client.get("/api/v1/reports/week").json()["data"]
    assert (week["start"], week["end"]) == ("2026-12-28", "2027-01-01")
    assert week["edited"] == {"total": 1, "days": {"2026-12-28": 1, "2027-01-01": 1}}
    with db.engine.begin() as conn:
        store(locked_tx(db, conn), "reports_enabled", False)
    assert client.get("/api/v1/reports/week").status_code == 403
