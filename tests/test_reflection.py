from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app.core.types import uid, digest
from app.modules.reflection.periods import block_text, locate, span
from api_client import data, expected, post
from trash_commands import recycle
from capture_commands import command, scope
from project_commands import send


def test_summary_anchors_are_content_checked():
    text = block_text([("完成", uid(), "正文\n[插入](note:foo)")])
    block = digest(text)
    assert locate("上文\n" + text + "\n手写", block)[0] == "intact"
    assert locate(text + "\n" + text, block)[0] == "edited"
    assert locate(text.replace("正文", "手写"), block)[0] == "edited"
    assert locate("手写", block)[0] == "missing"
    assert span("quarter", date(2026, 12, 17)) == (date(2026, 10, 1), date(2027, 1, 1), "2026-Q4")


def test_leading_summary_skips_unrelated_markdown_but_embedded_blocks_still_parse(monkeypatch):
    from app.modules.notes.document_parser import parser

    text = block_text([("完成", uid(), "发布计划")])
    previous = digest(text)
    parsed = []
    original = parser.parse

    def read(body):
        parsed.append(len(body))
        return original(body)

    monkeypatch.setattr(parser, "parse", read)
    assert locate(text + "\n\n" + "手写内容\n\n" * 1024, previous)[0] == "intact"
    assert locate(text + "\n\n" + text, previous)[0] == "edited"
    assert locate(text.replace("发布", "改过"), previous)[0] == "edited"
    assert not parsed
    fenced = f"前置文字\n\n```\n{text}\n```"
    assert locate(fenced, previous)[0] == "edited"
    assert locate("前置文字\n\n" + text, previous)[0] == "intact"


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


def test_period_protects_manual_edits_and_rechecks_facts_on_commit(client):
    origin = scope(client)
    capture = command(origin, body="周期内容")
    url = "/api/v1/periods/week/" + capture["day_key"]

    def change(action, view=None):
        fields = expected(view) if view else dict(**origin, operation_id=uid())
        return client.post(url, json={**fields, "action": action})

    nid = data(change("open"))["note_id"]
    note = "/api/v1/notes/" + nid
    assert data(change("blank"))["note_id"] == nid
    current = data(client.get(url))
    assert current["state"] == "current"
    data(client.post("/api/v1/captures", json=capture))
    assert change("refresh", current).json()["error"]["code"] == "EDIT_TOKEN_INVALID"
    stale = data(client.get(url))
    assert stale["state"] == "intact" and stale["revision"] == current["revision"]
    data(change("refresh", stale))
    updated = data(client.get(url))
    assert updated["state"] == "current"
    old = data(client.get(note))
    assert "速记" in old["markdown"]
    manual = "手写开头\n\n" + old["markdown"].replace("速记", "自改") + "手写结尾"
    data(client.put(note + "/content", json=dict(
        **{k: old[k] for k in ("library_id", "edit_token", "title")},
        library_epoch=client.epoch, base_revision=old["revision"], base_content_hash=old["content_hash"],
        save_kind="manual", operation_id=uid(), writer_id=uid(), client_seq="1", markdown=manual,
    )))
    assert change("refresh", updated).json()["error"]["code"] == "REVISION_CONFLICT"
    edited = data(client.get(url))
    assert edited["state"] == "edited"
    for action in ("insert", "refresh"):
        assert change(action, edited).json()["error"]["code"] == "CHECK_SOURCE"
    saved = data(client.get(note))
    assert saved["markdown"] == manual
    data(recycle(client, "note", nid, saved["revision"]))
    trash = data(client.get(url))
    assert trash["state"] == "trashed"
    for action in ("blank", "open", "insert", "refresh"):
        assert change(action, trash).json()["error"]["code"] == "NOTE_DELETED"
    assert data(change("unbind", trash)) == {"note_id": None}
    assert data(client.get(url))["state"] == "new"
    assert client.get(note).status_code == 410


def test_period_commands_read_only_the_required_inputs(client, sql_calls):
    url = "/api/v1/periods/month/2026-12-29"
    origin = scope(client)
    created = data(client.post(url, json=dict(**origin, operation_id=uid(), action="open")))

    def reads(table):
        return sum(q.startswith("SELECT") and f"FROM {table} " in " ".join(q.split()) for q in sql_calls)

    sql_calls.clear()
    assert data(client.post(url, json=dict(**origin, operation_id=uid(), action="blank"))) == created
    assert reads("notes") == 1 and reads("tasks") == 0
    assert not any("notes.markdown" in q for q in sql_calls)

    info = data(client.get(url))
    assert info["state"] == "current"
    sql_calls.clear()
    assert data(client.post(url, json=dict(**expected(info), action="refresh"))) == created
    for table in ("period_bindings", "notes", "library_heads", "tasks"):
        assert reads(table) == 1, table
    # Task completions also reference business_events, only the block reads its delta.
    assert sum("business_events.delta" in q for q in sql_calls if q.startswith("SELECT")) == 1
    assert data(client.get(url))["revision"] == info["revision"]


def test_report_period_and_detail_use_identical_task_events(client, sql_calls):
    pid = send(client, "create", title="阅读")["id"]
    target = send(client, "link", id=pid, title="第二章")["target_id"]
    for _ in range(3):
        send(client, "complete", id=target)
    sql_calls.clear()
    response = client.get("/api/v1/reports")
    assert not any("tasks.revision" in sql or "tasks.created_at" in sql for sql in sql_calls)
    assert sum(
        "library_heads.last_change_seq" in sql or "min(business_events.library_day)" in sql
        for sql in sql_calls
    ) == 1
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
    from app.modules.features import store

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
        store(locked_tx(db, conn), {"reports_enabled": False})
    assert client.get("/api/v1/reports/week").status_code == 403
