import json
from datetime import date, datetime


from ai_commands import confirmed_post, enable
from app.modules.ai import service
from app.modules.ai.global_context import window
from app.modules.tasks import dates
from test_knowledge_discovery import drain
from test_notes import post
from test_projects import send
from test_scope_preview import review, submit

GLOBAL = dict(kind="all", include_global=True)
API = "/api/v1/ai/"


def setup(client):
    enable(client)
    provider = post(client, "/providers", display_name="全局测试", kind="mock").json()["data"]
    return dict(provider_id=provider["id"], question="列出本周的所有待办事项")


def test_calendar_windows():
    today = date(2026, 12, 31)
    assert window("本周", today) == ("week", date(2026, 12, 28), date(2027, 1, 4))
    assert window("下个月", today) == ("month", date(2027, 1, 1), date(2027, 2, 1))
    assert window("今天", today) == ("day", today, date(2027, 1, 1))
    assert window("最近状态", today) is None


def test_weekly_list_is_complete_and_opt_in(client, db, monkeypatch):
    cmd = setup(client)
    monkeypatch.setattr(dates, "now", lambda: datetime(2026, 12, 20, 16, 1))
    expected = set()
    for i in range(10):
        item = post(
            client, "/tasks", title=f"准备图册{i}", plan_kind="week", plan_start="2026-12-21"
        )
        expected.add(item.json()["data"]["id"])
    for day in (20, 21, 27, 28):
        item = post(client, "/tasks", title=f"核对{day}", due_date=f"2026-12-{day}")
        if day in (21, 27):
            expected.add(item.json()["data"]["id"])
    done = post(client, "/tasks", title="已结束", due_date="2026-12-23").json()["data"]
    send(client, "complete", id=done["id"])
    _, normal = review(client, scope={"kind": "all"}, **cmd)
    assert not normal["sources"]
    body, preview = review(client, scope=GLOBAL, **cmd)
    assert preview["context"]["range_start"] == "2026-12-21"
    assert preview["context"]["tasks_read"] == preview["context"]["tasks_available"] == 12
    assert {e["source_id"] for e in preview["sources"]} == expected
    calls = []

    def model(_config, _secret, messages, _kind):
        calls.append(json.loads(messages[-1]["content"]))
        return {
            "answer": "本周清单",
            "citations": [e["evidence_id"] for e in calls[-1]["evidence"]],
        }

    monkeypatch.setattr(service, "invoke", model)
    ack = submit(client, body)
    drain(db)
    result = client.get(API + "requests/" + ack["request_id"]).json()["data"]
    assert result["state"] == "completed"
    assert {e["source_id"] for e in calls[0]["evidence"]} == expected
    assert all(e["state"] == "active" for e in result["evidence"])
    assert [e["evidence_id"] for e in result["evidence"]] == [f"E{i + 1}" for i in range(12)]
    assert all(e["title"] in result["result_json"]["answer"] for e in result["evidence"])
    assert (
        confirmed_post(
            client, "/ai/questions", scope={"kind": "all"}, session_id=ack["session_id"], **cmd
        ).status_code
        == 409
    )


def test_named_project_area_and_recent_activity(client, db):
    cmd = setup(client)
    area = send(client, "create", owner_type="area", title="创作")["id"]
    pid = send(client, "create", area_id=area, title="绘本", next_step="寄样")["id"]
    child = send(client, "create", parent_id=pid, title="校对")["id"]
    tid = send(client, "link", id=child, title="确认封面")["target_id"]
    nid = send(client, "link", id=pid, kind="note", title="颜色")["target_id"]
    other = send(client, "create", title="花园")["id"]
    for text in ("列出绘本项目的情况", "分析创作领域", "分析最近状态", "分析最近计划"):
        cmd["question"] = text
        body, preview = review(client, scope=GLOBAL, **cmd)
        ids = {e["source_id"] or e["note_id"] for e in preview["sources"]}
        assert {pid, child, tid, nid} <= ids
        if "最近" not in text:
            assert other not in ids
        if "领域" in text:
            assert area in ids
        item = next(e for e in preview["sources"] if e["source_id"] == tid)
        assert item["metadata_json"]["owner_ids"] == [child]
        req = submit(client, body)
        drain(db)
        answer = client.get(API + "requests/" + req["request_id"]).json()["data"]
        assert answer["state"] == "completed"
        assert all(e["state"] == "active" for e in answer["evidence"])


def test_changed_inventory_requires_new_confirmation(client):
    cmd = setup(client)
    cmd["question"] = "分析最近计划"
    body, _ = review(client, scope=GLOBAL, **cmd)
    post(client, "/tasks", title="新记录")
    assert client.post(API + "questions", json=body).status_code == 409
    for invalid in [
        dict(GLOBAL, task_ids=[]),
        dict(GLOBAL, kind="selected_notes"),
        dict(GLOBAL, include_global=1),
    ]:
        assert confirmed_post(client, "/ai/questions", scope=invalid, **cmd).status_code == 422


def test_empty_week_is_not_an_unsupported_guess(client, db):
    body, preview = review(client, scope=GLOBAL, mode="agent", **setup(client))
    assert not preview["payloads"]
    ack = submit(client, body)
    drain(db)
    result = client.get(API + "requests/" + ack["request_id"]).json()["data"]["result_json"]
    assert "没有找到" in result["answer"] and not result["citations"]
