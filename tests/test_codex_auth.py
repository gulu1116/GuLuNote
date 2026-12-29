import json
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.infrastructure.schema import receipts
from app.main import create_app
from app.modules.ai import codex
from app.core.types import uid
from api_client import post
from ai_commands import confirmed_post, enable


def test_official_auth_controls_revision_replay_and_no_codes_in_receipts(client, db, monkeypatch):
    enable(client)
    seen = []

    def bridge(config, library_id, provider_id, action, **kwargs):
        seen.append((library_id, provider_id, action, kwargs))
        if action == "login":
            return {
                "state": "pending",
                "userCode": "SYNTHETIC-DEVICE-CODE",
                "verificationUrl": "https://auth.openai.com/codex/device",
            }
        return {"authenticated": False, "login": None}

    monkeypatch.setattr(codex, "call", bridge)
    p = post(
        client, "/providers", display_name="官方账号", kind="codex", parameters={"agent_mode": True}
    ).json()["data"]
    operation = uid()
    body = {"operation_id": operation, "library_epoch": client.epoch, "expected_revision": "1"}
    endpoint = f"/api/v1/providers/{p['id']}/codex/login"
    assert client.post(endpoint, json=body).status_code == 409
    assert not seen
    client.headers["X-Confirm-Login"] = p["id"]
    login = client.post(endpoint, json=body)
    assert login.status_code == 200 and login.json()["data"]["revision"] == "2"
    replay = client.post(endpoint, json=body)
    assert replay.status_code == 200 and replay.headers["x-operation-replayed"] == "true"
    assert len(seen) == 1 and seen[0][3]["operation_id"] == operation
    assert "SYNTHETIC-DEVICE-CODE" not in replay.text
    assert seen[0][3]["library_epoch"] == client.epoch
    with db.engine.connect() as conn:
        stored = list(conn.execute(select(receipts.c.response_json)).scalars())
    assert "SYNTHETIC-DEVICE-CODE" not in json.dumps(stored)
    logout = post(client, f"/providers/{p['id']}/codex/logout", expected_revision="2")
    assert logout.status_code == 200 and logout.json()["data"]["revision"] == "3"
    count = len(seen)
    replay = client.post(endpoint, json=body)
    assert replay.headers["x-operation-replayed"] == "true"
    assert "SYNTHETIC-DEVICE-CODE" not in replay.text
    stale = client.post(endpoint, json=dict(body, operation_id=uid()))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    assert len(seen) == count
    assert (
        post(
            client,
            f"/providers/{p['id']}/credentials",
            expected_revision="3",
            action="set",
            secret="not-accepted",
        ).status_code
        == 422
    )


def test_codex_account_controls_are_local_only(client, db, monkeypatch):
    p = post(client, "/providers", display_name="官方账号", kind="codex").json()["data"]
    monkeypatch.setattr(
        codex,
        "call",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not call bridge")),
    )
    with TestClient(create_app(db.config, management=False)) as remote:
        bootstrap = remote.get("/api/v1/bootstrap").json()["data"]
        remote.headers["x-csrf-token"] = bootstrap["csrf_token"]
        remote.epoch = bootstrap["library_epoch"]
        for path in ["status", "models"]:
            assert remote.get(f"/api/v1/providers/{p['id']}/codex/{path}").status_code == 403
        for path in ["login", "logout", "cancel-login"]:
            assert (
                post(
                    remote, f"/providers/{p['id']}/codex/{path}", expected_revision="1"
                ).status_code
                == 403
            )


def test_codex_logout_cancels_queued_note_requests(client, monkeypatch):
    enable(client)
    monkeypatch.setattr(codex, "call", lambda *args, **kwargs: {"authenticated": False})
    p = post(
        client, "/providers", display_name="官方账号", kind="codex", model="account-selected"
    ).json()["data"]
    note = post(client, "/notes", title="资料", markdown="只读资料").json()["data"]["id"]
    request = confirmed_post(
        client,
        "/ai/questions",
        provider_id=p["id"],
        question="资料",
        scope={"kind": "selected_notes", "note_ids": [note]},
    ).json()["data"]
    assert (
        post(client, f"/providers/{p['id']}/codex/logout", expected_revision="1").status_code == 200
    )
    assert (
        client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]["state"]
        == "cancelled"
    )
    assert client.get("/api/v1/jobs/" + request["job_id"]).json()["data"]["state"] == "cancelled"


def test_deleting_codex_config_queues_and_completes_auth_cleanup(client, db, monkeypatch):
    from app.worker.main import run_once

    seen = []
    monkeypatch.setattr(codex, "call", lambda *args, **kwargs: seen.append((args[3], kwargs)) or {})
    p = post(client, "/providers", display_name="清理账号", kind="codex").json()["data"]
    assert post(client, f"/providers/{p['id']}/delete", expected_revision="1").status_code == 200
    assert run_once(db)
    assert len(seen) == 1 and seen[0][0] == "logout"
    assert seen[0][1]["library_epoch"] == client.epoch
    assert seen[0][1]["revision"] == 2
    assert seen[0][1]["operation_id"]
    assert not client.get("/api/v1/providers").json()["data"]["items"]


def test_cancel_pending_login_and_list_models_with_the_current_feature_grant(client, monkeypatch):
    enable(client)
    provider = post(client, "/providers", display_name="官方", kind="codex").json()["data"]
    base = "/providers/" + provider["id"]
    pending = False

    def bridge(config, library_id, provider_id, action, **kwargs):
        nonlocal pending
        assert provider_id == provider["id"] and kwargs["library_epoch"] == client.epoch
        if action == "models":
            return {"items": [{"model": "fixture"}]}
        if action == "login":
            pending = True
            return {"state": "pending"}
        if action == "cancel_login":
            pending = False
            return {"cancelled": True}
        assert action == "status"
        return {"authenticated": False, "login": {"state": "pending"} if pending else None}

    monkeypatch.setattr(codex, "call", bridge)
    client.headers["X-Confirm-Login"] = provider["id"]
    started = post(client, base + "/codex/login", expected_revision="1").json()["data"]
    status = "/api/v1" + base + "/codex/status"
    assert client.get(status).json()["data"]["login"]["state"] == "pending"
    cancelled = post(client, base + "/codex/cancel-login", expected_revision=started["revision"])
    assert cancelled.json()["data"]["cancelled"]
    assert client.get(status).json()["data"]["login"] is None
    for path in ("/codex/models", "/models"):
        assert client.get("/api/v1" + base + path).json()["data"]["items"] == [{"model": "fixture"}]
