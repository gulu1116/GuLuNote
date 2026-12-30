"""Reject unsafe or unusable provider outputs before they become user results."""

import json
import httpx
import pytest

from app.core.errors import Problem
from app.modules.ai import provider, service
from app.worker.main import run_once
from api_client import post
from ai_commands import confirmed_post, enable


def ask(client, db, *, workflow="general", with_note=True):
    enable(client)
    config = post(client, "/providers", display_name="输出边界测试", kind="mock").json()["data"]
    scope = {"kind": "all"}
    if with_note:
        note = post(client, "/notes", title="明确依据", markdown="原文只说明应先检查日志。").json()["data"]
        scope = {"kind": "selected_notes", "note_ids": [note["id"]]}
    response = confirmed_post(client, "/ai/questions", question="应该怎么办", provider_id=config["id"],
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
    assert "模型没有给出可核对的来源" in result["result_json"]["answer"]
    assert "没有依据的确定结论" not in result["result_json"]["answer"]
    response = post(client, "/ai/cards", request_id=result["id"], kind="project", title="不能保存")
    assert response.status_code == 422


def test_empty_scope_project_explains_insufficient_evidence_without_calling_model(client, db, monkeypatch):
    def forbidden(*args):
        raise AssertionError("An empty scope must not be sent to a model")

    monkeypatch.setattr(service, "invoke", forbidden)
    result, _ = ask(client, db, workflow="project", with_note=False)
    assert result["state"] == "completed" and result["result_json"]["no_evidence"] is True
    assert "检索未找到" in result["result_json"]["answer"]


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


@pytest.mark.parametrize("opening", ["```json", "```JSON", "```"])
def test_chat_accepts_one_fenced_json_object(opening):
    answer = {"answer": "示例 ```", "citations": ["E1"]}
    text = f"\n{opening}\r\n{json.dumps(answer, indent=2)}\r\n```\n"
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": text}}]}))
    assert provider.invoke(CONFIG, "synthetic", [], "question", transport) == answer


@pytest.mark.parametrize("content", [
    "说明\n```json\n{}\n```",
    "```json\n{}\n```\n说明",
    "```json\n{}\n```\n```json\n{}\n```",
    "```python\n{}\n```",
    "```json\n{}",
    "```json\n[]\n```",
    '```json\n{"a":1,"a":2}\n```',
    '```json\n{"score":NaN}\n```',
    None,
])
def test_chat_rejects_ambiguous_or_invalid_model_text(content):
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}))
    with pytest.raises(Problem) as error:
        provider.invoke(CONFIG, "synthetic", [], "question", transport)
    assert error.value.code == "PROVIDER_FORMAT"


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


def test_analysis_signed_part_keeps_key_order_nested_metadata_and_original_text():
    from app.modules.ai.analysis_context import AnalysisParts

    prefix = [{"role": "system", "content": "分析"}]
    text = '原文 "a"\r\n🌙' * 1600
    source = {"title": "标题", "excerpt": text, "metadata_json": {"z": 1, "a": [{"y": 2, "b": 0}]}}
    data = {"question": "分析", "evidence": [source], "folders": [{"path": ["目录"], "folder_id": "3"}]}
    plan = AnalysisParts(prefix, data)
    assert len(plan.parts) > 1
    for i, part in enumerate(plan.parts):
        messages, used = plan.part(i)
        # The signed format first sorts the complete input, then appends part and parts.
        expected = json.loads(json.dumps(data, sort_keys=True))
        expected["evidence"][0]["excerpt"] = part
        expected.update(part=i + 1, parts=len(plan.parts))
        assert messages == [*prefix, {"role": "user", "content": json.dumps(expected, ensure_ascii=False)}]
        assert used == expected["evidence"]
    assert data["evidence"][0]["excerpt"] == text


def test_analysis_rechecks_each_part_and_repairs_format_once():
    from app.modules.ai.analysis_context import AnalysisParts, analyze_parts
    valid = {"summary": "保留原文限制。", "keywords": [], "folder_candidates": [], "tag_suggestions": []}
    messages = [{"role": "system", "content": "返回分析 JSON"}]
    plan = AnalysisParts(messages, {"evidence": [{"excerpt": "校验失败禁止覆盖。"}]})
    calls = []
    def generate(history, step):
        calls.append((history, step))
        return {"summary": "不完整的分析"} if len(calls) == 1 else valid.copy()
    result = analyze_parts(plan, generate, lambda *args: None)
    assert result["format_retries"] == 1 and result["summary"] == valid["summary"]
    assert [step for _, step in calls] == [0, 1]
    assert "未通过校验" in calls[1][0][0]["content"]
    assert "未通过校验" not in messages[0]["content"]


def test_analysis_repair_does_not_accept_fabricated_quotes_or_repeat_auth_calls():
    from app.modules.ai.analysis_context import AnalysisParts, analyze_parts
    from app.core.errors import Problem
    messages = [{"role": "system", "content": "分析"}]
    plan = AnalysisParts(messages, {"evidence": [{"excerpt": "校验失败禁止覆盖。"}]})
    calls = []
    def invented(history, step):
        calls.append(step)
        return {"summary": "摘要", "keywords": [], "folder_candidates": [], "tag_suggestions": [],
                "action_items": [{"title": "不可执行", "quote": "不存在的依据"}]}
    with pytest.raises(Problem, match="真实原文"):
        analyze_parts(plan, invented, lambda *args: None)
    assert calls == [0, 1]
    def unavailable(history, step):
        calls.append(step)
        raise Problem("PROVIDER_AUTH_REQUIRED", "请登录")
    calls.clear()
    with pytest.raises(Problem, match="请登录"):
        analyze_parts(plan, unavailable, lambda *args: None)
    assert calls == [0]
