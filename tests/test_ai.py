import httpx
from app.worker.main import run_once
from app.modules.ai.provider import invoke
from api_client import post
from ai_commands import confirmed_post, enable


def test_mock_sources_and_deletion(client, db):
    enable(client)
    c = client
    n = post(c, "/notes", title="上传失败", markdown="上传失败后每小时重试。").json()["data"]["id"]
    p = post(c, "/providers", display_name="模拟验收", kind="mock").json()["data"]["id"]
    r = confirmed_post(
        c,
        "/ai/questions",
        question="上传失败",
        provider_id=p,
        scope={"kind": "selected_notes", "note_ids": [n]},
    ).json()["data"]["request_id"]
    assert run_once(db)
    result = c.get("/api/v1/ai/requests/" + r).json()["data"]
    assert result["state"] == "completed"
    assert result["result_json"]["mock"]
    assert result["evidence"][0]["note_id"] == n
    preview = post(c, "/deletion-previews", target_type="note", target_id=n).json()["data"][
        "preview_token"
    ]
    post(c, "/deletions", preview_token=preview)
    result = c.get("/api/v1/ai/requests/" + r).json()["data"]
    assert (
        result["state"] == "sources_deleted"
        and result["result_json"] is None
        and result["evidence"][0]["excerpt"] == ""
    )


def test_http_adapter_simulated_transport():
    seen = []

    def handle(req):
        seen.append(req)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"answer":"依据资料","citations":["E1"]}'}}]
            },
        )

    p = {
        "kind": "openai_compatible_chat_completions",
        "endpoint": "https://provider.example/v1",
        "model": "configured-model",
        "parameters_json": {},
    }
    result = invoke(
        p,
        "test-secret",
        [{"role": "user", "content": "synthetic"}],
        "question",
        httpx.MockTransport(handle),
    )
    assert result["citations"] == ["E1"]
    assert seen[0].url.path == "/v1/chat/completions"


def test_http_simulated_failures_and_bounded_retries(monkeypatch):
    import pytest
    from app.core.errors import Problem
    from app.modules.ai import provider

    monkeypatch.setattr(provider.time, "sleep", lambda _: None)
    p = {
        "kind": "openai_compatible_chat_completions",
        "endpoint": "https://provider.example/v1",
        "model": "synthetic-model",
        "parameters_json": {},
    }
    for code, expected_count, error in [
        (401, 1, "PROVIDER_AUTH_REQUIRED"),
        (429, 3, "PROVIDER_RATE_LIMIT"),
        (503, 3, "PROVIDER_UNAVAILABLE"),
        (200, 1, "PROVIDER_FORMAT"),
    ]:
        seen = []

        def handle(req):
            seen.append(req)
            return httpx.Response(code, json={"wrong": "format"}, headers={"Retry-After": "0"})

        with pytest.raises(Problem) as raised:
            invoke(p, "synthetic-secret", [], "question", httpx.MockTransport(handle))
        assert raised.value.code == error
        assert len(seen) == expected_count
    seen = []

    def timeout(req):
        seen.append(req)
        raise httpx.ReadTimeout("synthetic timeout", request=req)

    with pytest.raises(Problem) as raised:
        invoke(p, "synthetic-secret", [], "question", httpx.MockTransport(timeout))
    assert raised.value.code == "PROVIDER_UNAVAILABLE" and len(seen) == 3


def test_waiting_analysis_events_keep_heartbeats_and_terminal_fallback(client, db, monkeypatch, sql_calls):
    import json
    from types import SimpleNamespace
    from sqlalchemy import update
    from app.infrastructure.schema import jobs
    from app.modules.ai import routes

    enable(client)
    note = post(client, "/notes", title="笔记", markdown="原文").json()["data"]
    provider = post(client, "/providers", kind="mock", display_name="本地").json()["data"]
    accepted = confirmed_post(
        client, "/ai/analyses", note_id=note["id"], source_revision=note["revision"],
        provider_id=provider["id"],
    ).json()["data"]
    path = "/api/v1/ai/requests/" + accepted["request_id"]
    pauses = []

    def step(seconds):
        pauses.append(seconds)
        if len(pauses) == 2:
            with db.engine.begin() as conn:
                conn.execute(update(jobs).where(jobs.c.id == accepted["job_id"]).values(
                    state="needs_confirmation", last_error="NEEDS_REVIEW",
                ))

    monkeypatch.setattr(routes, "time", SimpleNamespace(sleep=step))
    sql_calls.clear()
    events = client.get(path + "/events", headers={"last-event-id": "unknown"})
    assert sum("FROM ai_citations" in q for q in sql_calls) == 1
    prefix = ": heartbeat\n\n" * 2 + "id: 1\nevent: completed\ndata: "
    assert events.status_code == 200 and pauses == [1, 1] and events.text.startswith(prefix)
    final = json.loads(events.text.removeprefix(prefix))
    assert final == client.get(path).json()["data"]
    assert final["state"] == "needs_confirmation" and final["error"] == "NEEDS_REVIEW"
    sql_calls.clear()
    assert not client.get(path + "/events", headers={"last-event-id": "1"}).content
    assert not any("FROM ai_citations" in q for q in sql_calls)
    assert client.get(path + "%20/events").status_code == 404
    assert client.get("/api/v1/ai/requests/missing/events").status_code == 404


def test_completed_analysis_event_is_not_repeated_on_reconnect(client, db):
    enable(client)
    note = post(client, "/notes", title="工作", markdown="整理周报").json()["data"]
    provider = post(client, "/providers", kind="mock", display_name="测试").json()["data"]
    accepted = confirmed_post(
        client, "/ai/analyses", note_id=note["id"], source_revision=note["revision"],
        provider_id=provider["id"],
    ).json()["data"]
    assert run_once(db)
    rid = accepted["request_id"]
    result = client.get("/api/v1/ai/analyses/" + rid).json()["data"]
    assert result["state"] == "completed"
    path = "/api/v1/ai/requests/" + rid
    events = client.get(path + "/events")
    assert events.headers["content-type"].startswith("text/event-stream")
    assert events.text.count("event: completed") == 1 and rid in events.text
    replay = client.get(path + "/events", headers={"last-event-id": "1"})
    assert replay.is_success and not replay.content
    assert client.get(path + "/actions").json()["data"]["items"] == []
