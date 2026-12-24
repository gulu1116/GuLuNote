from app.core.errors import Problem
from app.modules.ai import codex
from app.worker.main import run_once
from test_notes import post
from ai_commands import confirmed_post, enable


def test_connection_presence_is_independent_from_model_tests(client, monkeypatch):
    enable(client)
    assert client.get("/api/v1/ai/connections").json()["data"] == {
        "known": True,
        "codex_authenticated": False,
        "api_configured": 0,
        "connected": False,
    }
    p = post(client, "/providers", display_name="账号", kind="codex").json()["data"]
    monkeypatch.setattr(
        codex,
        "call",
        lambda *args, **kwargs: {
            "authenticated": True,
            "account": {"email": "private@example.com"},
        },
    )
    response = client.get("/api/v1/ai/connections")
    assert response.json()["data"]["connected"]
    assert "email" not in response.text and "private" not in response.text
    assert not client.get("/api/v1/providers").json()["data"]["items"][0]["verified"]

    def offline(*args, **kwargs):
        raise Problem("CODEX_UNAVAILABLE", "offline", 503)

    monkeypatch.setattr(codex, "call", offline)
    assert client.get("/api/v1/ai/connections").json()["data"]["known"] is False
    p = post(
        client,
        "/providers",
        display_name="API",
        kind="openai_compatible_chat_completions",
        endpoint="http://127.0.0.1:9000/v1",
    ).json()["data"]
    assert not client.get("/api/v1/ai/connections").json()["data"]["connected"]
    post(
        client,
        f"/providers/{p['id']}/credentials",
        expected_revision="1",
        action="set",
        secret="test",
    )
    assert client.get("/api/v1/ai/connections").json()["data"]["connected"]


def test_question_mode_is_per_request_and_cannot_change_inside_session(client, db):
    enable(client)
    n = post(client, "/notes", title="模式", markdown="模式测试内容").json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    fields = dict(
        question="模式测试",
        provider_id=p["id"],
        scope={"kind": "selected_notes", "note_ids": [n["id"]]},
    )
    first = confirmed_post(client, "/ai/questions", mode="basic", **fields).json()["data"]
    assert run_once(db)
    assert (
        client.get("/api/v1/ai/requests/" + first["request_id"]).json()["data"]["state"]
        == "completed"
    )
    assert (
        confirmed_post(
            client,
            "/ai/questions",
            mode="agent",
            session_id=first["session_id"],
            **fields,
        ).status_code
        == 409
    )
    assert (
        confirmed_post(
            client,
            "/ai/questions",
            mode="basic",
            session_id=first["session_id"],
            **fields,
        ).status_code
        == 202
    )
