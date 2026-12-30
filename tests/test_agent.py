import json
import httpx
import pytest
from app.modules.ai import service
from app.modules.ai.provider import invoke
from app.worker.main import run_once
from api_client import post
from ai_commands import confirmed_post, enable


def setup_agent(client):
    enable(client)
    provider = post(
        client,
        "/providers",
        display_name="合成 Agent",
        kind="openai_compatible_chat_completions",
        endpoint="https://agent.example/v1",
        model="synthetic-agent",
        parameters={"agent_mode": True},
    ).json()["data"]
    post(
        client,
        f"/providers/{provider['id']}/credentials",
        expected_revision="1",
        action="set",
        secret="synthetic-only",
    )
    note = post(
        client, "/notes", title="上传操作", markdown="失败后先校验校验和，再重新上传。"
    ).json()["data"]["id"]
    other = post(client, "/notes", title="范围外秘密", markdown="OUTSIDE_SCOPE_CANARY_726").json()[
        "data"
    ]["id"]
    return provider["id"], note, other


def simulate_reply(monkeypatch, reply):
    # Exercise dispatch authorization on each request, including tool follow-ups.
    def respond(request):
        content = json.dumps(reply(request))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(
        service, "invoke",
        lambda *args: invoke(*args, httpx.MockTransport(respond)),
    )


def ask(client, pid, note):
    return confirmed_post(
        client,
        "/ai/questions",
        provider_id=pid,
        expected_provider_revision="2",
        question="有什么处理办法？",
        scope={"kind": "selected_notes", "note_ids": [note]},
    ).json()["data"]


@pytest.mark.parametrize("wrapped", [True, False])
def test_agent_real_database_and_simulated_http_search_read_answer(client, db, monkeypatch, wrapped):
    pid, note, _ = setup_agent(client)
    seen = []
    replies = [
        {"action": "search_notes", "query": "上传"},
        {"action": "read_note", "note_id": note, "query": "校验"},
        {"action": "final", "result": {"answer": "先校验校验和，再重试。", "citations": ["E1"]}},
    ]

    if not wrapped:
        replies[-1] = replies[-1]["result"]

    def handle(request):
        seen.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer synthetic-only"
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(replies.pop(0))}}]}
        )

    monkeypatch.setattr(
        service,
        "invoke",
        lambda p, key, messages, kind: invoke(p, key, messages, kind, httpx.MockTransport(handle)),
    )
    request = ask(client, pid, note)
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "completed"
    assert result["result_json"]["agent"] is True and result["result_json"]["mock"] is False
    assert len(result["result_json"]["agent_steps"]) == 2
    assert result["evidence"][0]["note_id"] == note
    assert "校验和" in result["evidence"][0]["excerpt"]
    assert len(seen) == 3 and all(s["model"] == "synthetic-agent" for s in seen)
    assert "OUTSIDE_SCOPE_CANARY_726" not in json.dumps(seen)
    assert (
        client.get("/api/v1/notes/" + note).json()["data"]["markdown"]
        == "失败后先校验校验和，再重新上传。"
    )


@pytest.mark.parametrize("attack", ["outside", "shell", "extra_scope", "wrong_type"])
def test_agent_rejects_unknown_tools_and_out_of_scope_reads(client, db, monkeypatch, attack):
    pid, note, other = setup_agent(client)
    commands = {
        "outside": {"action": "read_note", "note_id": other},
        "shell": {"action": "exec", "command": "cat /secrets/key"},
        "extra_scope": {"action": "search_notes", "query": "秘密", "scope": {"kind": "all"}},
        "wrong_type": {"action": "read_note", "note_id": {}},
    }
    simulate_reply(monkeypatch, lambda *args: commands[attack])
    request = ask(client, pid, note)
    url = "/api/v1/ai/requests/" + request["request_id"]
    approved = client.get(url).json()["data"]["evidence"]
    assert [item["note_id"] for item in approved] == [note]
    run_once(db)
    result = client.get(url).json()["data"]
    assert result["state"] == "needs_confirmation" and result["evidence"] == approved
    assert "OUTSIDE_SCOPE_CANARY_726" not in json.dumps(result)
    assert set(result["result_json"]) == {"error"}
    assert result["result_json"]["error"] in {
        "AGENT_SCOPE_VIOLATION",
        "AGENT_TOOL_REJECTED",
        "PROVIDER_FORMAT",
    }
    assert client.get("/api/v1/notes/" + other).status_code == 200


def test_agent_step_limit_and_cancel_stop_further_model_calls(client, db, monkeypatch):
    pid, note, _ = setup_agent(client)
    calls = []

    def forever(*args):
        calls.append(1)
        return {"action": "search_notes", "query": "没有匹配的字串"}

    simulate_reply(monkeypatch, forever)
    request = ask(client, pid, note)
    run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "needs_confirmation"
    assert result["result_json"] == {"error": "AGENT_STEP_LIMIT"}
    assert len(calls) == 8
    request = ask(client, pid, note)

    def cancel(*args):
        post(client, f"/ai/requests/{request['request_id']}/cancel")
        return {"action": "final", "result": {"answer": "迟到答案", "citations": []}}

    simulate_reply(monkeypatch, cancel)
    run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "cancelled" and result["result_json"] is None


def test_agent_source_deletion_during_followup_clears_evidence(client, db, monkeypatch):
    pid, note, _ = setup_agent(client)
    calls = []

    def model(*args):
        calls.append(1)
        if len(calls) == 1:
            return {"action": "search_notes", "query": "上传"}
        preview = post(client, "/deletion-previews", target_type="note", target_id=note).json()[
            "data"
        ]["preview_token"]
        post(client, "/deletions", preview_token=preview)
        return {"action": "final", "result": {"answer": "不得落库的旧摘录", "citations": ["E1"]}}

    simulate_reply(monkeypatch, model)
    request = ask(client, pid, note)
    run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "sources_deleted" and result["result_json"] is None
    assert result["evidence"][0]["excerpt"] == ""
    assert len(calls) == 2


@pytest.mark.parametrize("wrapped", [True, False])
def test_agent_keeps_new_sources_in_final_citation_whitelist(client, db, monkeypatch, wrapped):
    pid, note, _ = setup_agent(client)
    replies = [
        {"action": "read_note", "note_id": note},
        {"action": "final", "result": {"answer": "有据回答", "citations": ["E999"]}},
    ]
    if not wrapped:
        replies[-1] = replies[-1]["result"]
    simulate_reply(monkeypatch, lambda *args: replies.pop(0))
    request = ask(client, pid, note)
    run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "needs_confirmation" and result["error"] == "INVALID_CITATION"
    assert result["result_json"] is None


@pytest.mark.parametrize(
    "parameters",
    [{"agent_mode": "true"}, {"temperature": "hot"}, {"max_tokens": -1}, {"tools": ["shell"]}],
)
def test_provider_rejects_untyped_or_unregistered_agent_options(client, parameters):
    response = post(
        client,
        "/providers",
        display_name="无效配置",
        kind="openai_compatible_chat_completions",
        endpoint="https://agent.example/v1",
        model="synthetic",
        parameters=parameters,
    )
    assert response.status_code == 422


def test_provider_parameter_precedence_and_wire_fields(client):
    from app.modules.ai.provider import wire

    values = dict(
        kind="openai_compatible_chat_completions", display_name=" 模型 ", model=" 测试 ",
        endpoint="https://agent.example/v1/",
    )
    for params, message in [
        ({"temperature": False, "unregistered": 1}, "模型参数未登记"),
        ({"temperature": True}, "模型参数格式或范围不正确"),
        ({"max_tokens": 1.0}, "模型参数格式或范围不正确"),
        ({"agent_mode": 1}, "模型参数格式或范围不正确"),
    ]:
        result = post(client, "/providers", **values, parameters=params)
        assert result.status_code == 422
        assert result.json()["error"]["message"] == message
    for temperature, limit in ((0, 1), (2.0, 32768)):
        params = {"max_tokens": limit, "agent_mode": True, "temperature": temperature}
        pid = post(client, "/providers", **values, parameters=params).json()["data"]["id"]
        records = client.get("/api/v1/providers").json()["data"]["items"]
        saved = next(p for p in records if p["id"] == pid)
        assert saved["parameters_json"] == params
        expected = {"model": "测试", "messages": [], "temperature": temperature, "max_tokens": limit}
        assert wire(saved, []) == httpx.Request("POST", "https://agent.example", json=expected).content


def test_cancelling_during_retry_prevents_another_external_dispatch(client, db, monkeypatch):
    pid, note, _ = setup_agent(client)
    request = ask(client, pid, note)
    calls = []

    def limited(http_request):
        calls.append(http_request)
        post(client, f"/ai/requests/{request['request_id']}/cancel")
        return httpx.Response(429, json={"error": "synthetic limit"}, headers={"Retry-After": "0"})

    monkeypatch.setattr(
        service,
        "invoke",
        lambda p, key, messages, kind: invoke(p, key, messages, kind, httpx.MockTransport(limited)),
    )
    run_once(db)
    assert len(calls) == 1
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "cancelled" and result["result_json"] is None


@pytest.mark.parametrize("shape", ["direct", "explicit_exec", "explicit_null", "blank_summary"])
def test_agent_analysis_direct_final_keeps_source_and_tool_validation(client, db, monkeypatch, shape):
    enable(client)
    provider = post(client, "/providers", display_name="合成分析", kind="mock").json()["data"]
    note = post(client, "/notes", title="受测分析", markdown="校验失败禁止覆盖原库。").json()["data"]
    value = {"summary": "校验失败禁止覆盖原库。", "keywords": ["校验"],
             "folder_candidates": [], "tag_suggestions": []}
    if shape.startswith("explicit"):
        value["action"] = "exec" if shape == "explicit_exec" else None
    elif shape == "blank_summary":
        value["summary"] = "   "
    monkeypatch.setattr(service, "invoke", lambda *args: value.copy())
    ack = confirmed_post(client, "/ai/analyses", note_id=note["id"], source_revision=note["revision"],
               provider_id=provider["id"], mode="agent").json()["data"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + ack["request_id"]).json()["data"]
    if shape == "direct":
        assert result["state"] == "completed"
        assert result["result_json"]["summary"] == value["summary"]
        assert result["result_json"]["agent"] and result["result_json"]["coverage"]["complete"]
    else:
        assert result["state"] in {"failed", "needs_confirmation"}
        assert (result.get("error") or (result["result_json"] or {}).get("error")) in {"AGENT_TOOL_REJECTED", "PROVIDER_FORMAT"}
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"] == "校验失败禁止覆盖原库。"
