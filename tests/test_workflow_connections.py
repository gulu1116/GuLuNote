from app.core.errors import Problem
from app.modules.ai import codex
from app.worker.main import run_once
from api_client import post
from ai_commands import confirmed_post, enable


def test_ai_visibility_matches_full_settings_across_review_and_legacy_states(client, db, sql_calls):
    from app.infrastructure.schema import settings
    from app.modules.ai.schema import providers
    from app.modules import features
    from app.core.types import uid

    with db.engine.begin() as conn:
        lib = db.identity(conn)
        conn.execute(providers.insert().values(
            id=uid(), library_id=lib["id"], display_name="旧配置", kind="mock",
            endpoint="", model="", revision=1, parameters_json={},
        ))
    for saved, epoch in [(None, None), (False, None), (True, None),
                         (True, uid()), (None, client.epoch), (True, client.epoch), (False, client.epoch)]:
        with db.engine.begin() as conn:
            conn.execute(settings.delete())
            for key, value in (("ai_enabled", saved), ("feature_epoch", epoch), ("projects_enabled", True)):
                if value is not None:
                    conn.execute(settings.insert().values(
                        key=key, value_json=value, library_id=lib["id"], revision=1,
                    ))
            active = features.read(conn, lib)[1]["ai"]
        sql_calls.clear()
        state = client.get("/api/v1/ai/connections").json()["data"]
        assert state == dict(known=True, connected=active, codex_authenticated=False, api_configured=int(active))
        materials = client.get("/api/v1/ai/materials")
        assert materials.status_code == (200 if active else 403)
        if active:
            assert materials.json()["data"]["projects"] is True
        assert not any("ai_automation_rules" in q or "parameters_json" in q for q in sql_calls)
        legacy = saved is None and epoch is None
        assert sum("FROM provider_configs" in q for q in sql_calls) == 2 * legacy + active
        assert sum("FROM jobs" in q for q in sql_calls) == 2 * legacy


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
