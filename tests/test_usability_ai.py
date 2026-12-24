from ai_commands import confirmed_post, enable
import os
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import httpx
import pytest
from app.codex_bridge.protocol import CodexProcess, BridgeError
from app.codex_bridge.auth_relay import server as relay_server
from app.modules.ai import codex
from app.modules.ai.probe import run as probe
from app.modules.ai.provider import normalize_endpoint, list_models
from app.worker.main import run_once
from test_notes import post


def test_history_retains_question_source_model_and_latest_analysis(client, db):
    note = post(client, "/notes", title="资料", markdown="验收资料").json()["data"]
    enable(client)
    provider = post(
        client, "/providers", display_name="原模型", kind="mock", model="original"
    ).json()["data"]
    question = confirmed_post(
        client,
        "/ai/questions",
        question="验收",
        provider_id=provider["id"],
        scope={"kind": "selected_notes", "note_ids": [note["id"]]},
    ).json()["data"]
    assert run_once(db)
    analysis = confirmed_post(
        client,
        "/ai/analyses",
        note_id=note["id"],
        source_revision=note["revision"],
        provider_id=provider["id"],
    ).json()["data"]
    assert run_once(db)
    history = client.get("/api/v1/ai/history").json()["data"]["items"]
    assert len(history) == 1 and history[0]["id"] == question["request_id"]
    assert (
        history[0]["question"] == "验收" and history[0]["provider_snapshot"]["model"] == "original"
    )
    assert history[0]["scope_label"] == "已选 1 篇笔记"
    result = client.get(f"/api/v1/notes/{note['id']}/analysis").json()["data"]
    assert result["id"] == analysis["request_id"] and result["result_json"]["summary"]
    post(client, f"/providers/{provider['id']}/delete", expected_revision="1")
    assert (
        client.get("/api/v1/ai/history").json()["data"]["items"][0]["provider_snapshot"][
            "display_name"
        ]
        == "原模型"
    )


def test_probe_requires_search_read_and_citation_without_reading_user_notes():
    calls = []

    def generate(messages, step):
        calls.append(json.loads(json.dumps(messages)))
        if step == 0:
            return {"action": "search_notes", "query": "测试资料"}
        if step == 1:
            return {"action": "read_note", "note_id": "probe-note"}
        return {"action": "final", "result": {"answer": "校验值 GULU-42", "citations": ["E1"]}}

    assert probe(generate, lambda: None)["agent"]
    assert len(calls) == 3 and "GULU-42" not in json.dumps(calls[0])
    assert "尚未搜索" in calls[0][0]["content"]
    assert "搜索已完成" in calls[1][0]["content"]
    assert "搜索和读取均已完成" in calls[2][0]["content"]
    assert all("GULU-42" not in m["content"] for call in calls for m in call if m["role"] == "system")
    with pytest.raises(Exception):
        probe(
            lambda *_: {"action": "final", "result": {"answer": "ok", "citations": []}},
            lambda: None,
        )


def test_connection_and_knowledge_probe_have_distinct_current_revision_status(
    client, db, monkeypatch
):
    enable(client)
    p = post(client, "/providers", display_name="测试服务", kind="mock").json()["data"]
    post(client, f"/providers/{p['id']}/test", expected_revision="1")
    assert run_once(db)
    row = client.get("/api/v1/providers").json()["data"]["items"][0]
    assert row["verified"] and not row["agent_verified"]
    client.headers["X-Feature-Version"] = client.get("/api/v1/bootstrap").json()["data"]["capabilities"]["feature_state"]["version"]
    assert post(client, f"/providers/{p['id']}/test", expected_revision="1", agent_test=True).status_code == 200
    assert run_once(db)
    row = client.get("/api/v1/providers").json()["data"]["items"][0]
    assert row["verified"] and not row["agent_verified"] and row["agent_test_status"] == "failed"


def test_api_full_endpoint_normalization_and_model_listing():
    assert (
        normalize_endpoint(" https://example.invalid/v1/chat/completions/ ")
        == "https://example.invalid/v1"
    )
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"wrong": "invalid"}]})

    assert list_models(
        {"endpoint": "https://example.invalid/v1"}, "test-only", httpx.MockTransport(handle)
    ) == {"items": [{"model": "model-a"}]}
    assert seen[0].url.path == "/v1/models"
    assert normalize_endpoint("https://example.invalid/v1/models/") == "https://example.invalid/v1"


@pytest.mark.parametrize("status,code", [
    (401, "PROVIDER_AUTH_REQUIRED"), (403, "PROVIDER_AUTH_REQUIRED"),
    (429, "PROVIDER_RATE_LIMIT"), (503, "PROVIDER_UNAVAILABLE"),
])
def test_api_listing_reports_recoverable_errors(status, code):
    from app.core.errors import Problem

    transport = httpx.MockTransport(lambda _: httpx.Response(status, json={}))
    with pytest.raises(Problem) as raised:
        list_models({"endpoint": "https://example.invalid/v1"}, "test-only", transport)
    assert raised.value.code == code


def test_browser_login_uses_managed_flow_and_rejects_untrusted_urls(tmp_path, monkeypatch):
    process = CodexProcess.__new__(CodexProcess)
    process.login_lock = threading.RLock()
    process.login = None
    if os.name == "nt":
        from types import SimpleNamespace
        from app.desktop import isolation_host

        process.proc = SimpleNamespace(pid=os.getpid())
        monkeypatch.setattr(isolation_host, "callback_owner", lambda: None)
        monkeypatch.setattr(isolation_host, "callback_ready", lambda pid: pid == process.proc.pid)
    expected = "https://auth.openai.com/oauth/authorize?redirect_uri=" + quote(
        "http://localhost:1455/auth/callback", safe=""
    )
    calls = []

    def rpc(method, params, **kwargs):
        calls.append((method, params))
        return {"type": "chatgpt", "loginId": "synthetic", "authUrl": expected}

    process.rpc = rpc
    assert process.start_browser_login("one")["authUrl"] == expected
    assert calls == [("account/login/start", {"type": "chatgpt"})]
    process.login = None
    process.rpc = lambda *a, **k: {"type": "chatgpt", "authUrl": "https://example.invalid/login"}
    with pytest.raises(BridgeError):
        process.start_browser_login("two")


def test_browser_auth_endpoint_routes_without_storing_authorization_url(client, monkeypatch):
    calls = []

    def bridge(*args, **kwargs):
        calls.append(args[3])
        return {"authUrl": "https://auth.openai.com/synthetic", "state": "pending"}

    monkeypatch.setattr(codex, "call", bridge)
    enable(client)
    p = post(client, "/providers", display_name="账号", kind="codex").json()["data"]
    client.headers["X-Confirm-Login"] = p["id"]
    result = post(
        client, f"/providers/{p['id']}/codex/login", expected_revision="1", method="browser"
    )
    assert result.status_code == 200 and calls == ["browser_login"]


def test_local_callback_relay_only_forwards_callback_paths():
    paths = []

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"callback reached")

    target = ThreadingHTTPServer(("127.0.0.1", 0), Callback)
    relay = relay_server(("127.0.0.1", 0), target.server_port)
    for server in [target, relay]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{relay.server_port}"
        with httpx.Client(trust_env=False) as http:
            assert (
                http.get(url + "/auth/callback?code=synthetic&state=synthetic").text
                == "callback reached"
            )
            assert http.get(url + "/other").status_code == 404
            assert (
                http.get(url + "/auth/callback", headers={"Host": "untrusted.invalid"}).status_code
                == 404
            )
        assert paths == ["/auth/callback?code=synthetic&state=synthetic"]
    finally:
        for server in [relay, target]:
            server.shutdown()
            server.server_close()


def test_section_scope_history_has_real_section_label_and_jobs_have_friendly_summary(client, db):
    enable(client)
    p = post(client, "/providers", display_name="范围服务", kind="mock").json()["data"]
    section = next(
        s for s in client.get("/api/v1/sections").json()["data"]["items"] if s["code"] == "study"
    )
    response = confirmed_post(
        client,
        "/ai/questions",
        question="资料",
        provider_id=p["id"],
        scope={"kind": "section", "section_id": section["id"]},
    )
    assert response.status_code == 202
    history = client.get("/api/v1/ai/history").json()["data"]["items"]
    assert history[0]["scope_label"] == "学习"
    jobs = client.get("/api/v1/jobs").json()["data"]["items"]
    assert jobs[0]["summary"] == "问答：资料" and "payload_json" not in jobs[0]
