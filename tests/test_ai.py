import httpx
from app.worker.main import run_once
from app.modules.ai.provider import invoke
from test_notes import post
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
