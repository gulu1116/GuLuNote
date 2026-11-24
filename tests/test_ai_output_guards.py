"""Reject unsafe or unusable provider outputs before they become user results."""

import json
import httpx
import pytest

from app.core.errors import Problem
from app.modules.ai import provider, service
from app.worker.main import run_once
from test_notes import post


def ask(client, db, *, workflow="general", with_note=True):
    config = post(client, "/providers", display_name="输出边界测试", kind="mock").json()["data"]
    scope = {"kind": "all"}
    if with_note:
        note = post(client, "/notes", title="明确依据", markdown="原文只说明应先检查日志。").json()["data"]
        scope = {"kind": "selected_notes", "note_ids": [note["id"]]}
    response = post(client, "/ai/questions", question="应该怎么办", provider_id=config["id"],
                    mode="basic", workflow=workflow, scope=scope)
    assert response.status_code == 202, response.text
    request = response.json()["data"]
    assert run_once(db)
    return client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"], request


def test_uncited_answer_never_becomes_a_grounded_saved_result(client, db, monkeypatch):
    monkeypatch.setattr(service, "invoke", lambda *args: {"answer": "没有依据的确定结论", "citations": []})
    result, _ = ask(client, db)
    assert result["state"] == "completed"
    assert result["result_json"]["no_evidence"] is True
    assert "没有依据的确定结论" not in result["result_json"]["answer"]
    response = post(client, "/ai/cards", request_id=result["id"], kind="project", title="不能保存")
    assert response.status_code == 422


def test_empty_scope_project_explains_insufficient_evidence_without_calling_model(client, db, monkeypatch):
    def forbidden(*args):
        raise AssertionError("An empty scope must not be sent to a model")

    monkeypatch.setattr(service, "invoke", forbidden)
    result, _ = ask(client, db, workflow="project", with_note=False)
    assert result["state"] == "completed" and result["result_json"]["no_evidence"] is True


def test_blank_answer_is_a_format_failure(client, db, monkeypatch):
    monkeypatch.setattr(service, "invoke", lambda *args: {"answer": " \n\t", "citations": ["E1"]})
    result, request = ask(client, db)
    assert result["state"] != "completed"
    job = client.get("/api/v1/jobs/" + request["job_id"]).json()["data"]
    assert job["last_error"] == "PROVIDER_FORMAT"


def test_model_cannot_skip_study_quote_validation_with_a_no_evidence_flag(client, db, monkeypatch):
    monkeypatch.setattr(service, "invoke", lambda *args: {
        "answer": "不可信卡片", "citations": ["E1"], "no_evidence": True,
        "cards": [{"question": "错误问题", "answer": "凭空答案", "quote": "不在原文中的句子", "evidence_id": "E1"}],
    })
    result, request = ask(client, db, workflow="study")
    assert result["state"] != "completed"
    job = client.get("/api/v1/jobs/" + request["job_id"]).json()["data"]
    assert job["last_error"] == "PROVIDER_FORMAT"


CONFIG = {"kind": "openai_compatible_chat_completions", "endpoint": "https://provider.example/v1",
          "model": "test-model", "parameters_json": {}}


def test_provider_protocol_failure_is_bounded_and_user_safe(monkeypatch):
    monkeypatch.setattr(provider.time, "sleep", lambda _: None)
    attempts = []

    def fail(request):
        attempts.append(1)
        raise httpx.RemoteProtocolError("untrusted transport detail and secret")

    with pytest.raises(Problem) as error:
        provider.invoke(CONFIG, "synthetic-secret", [], "question", httpx.MockTransport(fail))
    assert error.value.code == "PROVIDER_UNAVAILABLE" and len(attempts) == 3
    assert "secret" not in error.value.message


def test_provider_response_limit_stops_reading_before_unbounded_json():
    reads = []

    class Oversized(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(100):
                reads.append(65536)
                yield b" " * 65536
            yield json.dumps({"choices": [{"message": {"content": json.dumps({"answer": "ok", "citations": []})}}]}).encode()

    def reply(request):
        return httpx.Response(200, stream=Oversized())

    with pytest.raises(Problem) as error:
        provider.invoke(CONFIG, "synthetic-secret", [], "question", httpx.MockTransport(reply))
    assert error.value.code == "PROVIDER_FORMAT"
    assert sum(reads) < 4_000_000


@pytest.mark.parametrize("content", [
    '{"answer":"ok","citations":[],"score":NaN}',
    '{"answer":"first","answer":"second","citations":[]}',
    '{"answer":"ok","citations":[],"score":Infinity}',
    '{"answer":"ok","citations":[],"score":1e9999}',
    r'{"answer":"\ud800","citations":[]}',
])
def test_model_json_rejects_nonfinite_numbers_and_duplicate_keys(content):
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}))
    with pytest.raises(Problem) as error:
        provider.invoke(CONFIG, "synthetic-secret", [], "question", transport)
    assert error.value.code == "PROVIDER_FORMAT"


@pytest.mark.parametrize("bad", [
    {"answer": 42, "citations": ["E1"]},
    {"answer": "GULU-42", "citations": [{}]},
    {"answer": "GULU-42", "citations": "E1"},
])
def test_knowledge_probe_handles_malformed_final_results_as_format_errors(bad):
    from app.modules.ai.probe import run

    def generate(messages, step):
        if step == 0:
            return {"action": "search_notes", "query": "测试资料"}
        if step == 1:
            return {"action": "read_note", "note_id": "probe-note"}
        return {"action": "final", "result": bad}

    with pytest.raises(Problem) as error:
        run(generate, lambda: None)
    assert error.value.code == "PROVIDER_FORMAT"


def test_knowledge_probe_rejects_parameters_rejected_by_real_data_tools():
    from app.modules.ai.probe import run

    with pytest.raises(Problem) as error:
        run(lambda *_: {"action": "search_notes", "query": "测试资料", "command": "forbidden"}, lambda: None)
    assert error.value.code == "AGENT_TOOL_REJECTED"


@pytest.mark.parametrize("filters", [{"days": True}, {"days": "14"}, {"pending_task": "false"}])
def test_generated_collection_filters_do_not_coerce_ambiguous_types(client, db, monkeypatch, filters):
    monkeypatch.setattr(service, "invoke", lambda *args: {"answer": "筛选解释", "citations": [], "filters": filters})
    result, request = ask(client, db, workflow="collection", with_note=False)
    assert result["state"] != "completed"
    assert client.get("/api/v1/jobs/" + request["job_id"]).json()["data"]["last_error"] == "PROVIDER_FORMAT"
