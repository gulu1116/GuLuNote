from unittest.mock import patch
from sqlalchemy import select
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.modules.ai.schema import providers, rules

API = "/api/v1"


def bootstrap(client):
    return client.get(API + "/bootstrap").json()["data"]


def test_features(client, db):
    boot = bootstrap(client)
    lid = boot["library_id"]
    assert not boot["capabilities"]["ai"]
    pid = uid()
    with db.engine.begin() as c:
        c.execute(providers.insert().values(
            id=pid, library_id=lid, kind="mock", display_name="legacy",
            model="mock", endpoint="", parameters_json={}, revision=1
        ))
        c.execute(rules.insert().values(
            id=uid(), library_id=lid, name="paused", provider_id=pid,
            source_folder_id=uid(), mode="suggest", enabled=False, revision=1,
            keywords_json=[], tag_names_json=[], daily_limit=1, created_at=now()
        ))
    with patch("app.modules.ai.codex.call") as call, patch("app.modules.ai.provider.list_models") as models:
        for path in ("/models", "/codex/models"):
            assert client.get(API + "/providers/" + pid + path).status_code == 403
        assert client.post(API + "/ai/questions", json={
            "operation_id": uid(), "library_epoch": client.epoch, "question": "test", "provider_id": pid
        }).status_code == 403
        assert not bootstrap(client)["capabilities"]["ai"]
        with db.engine.begin() as c:
            from app.infrastructure.uow import locked_tx
            from app.worker.queue import enqueue
            tx = locked_tx(db, c)
            jid = enqueue(tx, "legacy", {"provider_id": pid, "revision": 1}, uid())
            c.execute(jobs.update().where(jobs.c.id == jid).values(type="provider_test", state="succeeded"))
        assert bootstrap(client)["capabilities"]["ai"]
        assert not bootstrap(client)["capabilities"]["feature_state"]["automation"]
        assert client.get(API + "/providers").json()["data"]["items"][0]["verified"]
        assert client.get(API + "/ai/organization/rules").json()["data"]["items"][0]["enabled"] is False
        assert not call.called and not models.called


def preview(client, changes):
    boot = bootstrap(client)
    values = client.get(API + "/settings").json()["data"]
    body = {
        "operation_id": uid(), "library_epoch": client.epoch, "library_id": boot["library_id"],
        "authorization_version": boot["authorization_version"],
        "expected_revision": boot["capabilities"]["feature_state"]["revision"],
        "changes": [
            dict(key=k, value=v, expected_revision=values[k]["revision"]) for k, v in changes.items()
        ],
    }
    response = client.post(API + "/settings/preview", json=body)
    assert response.status_code == 200, response.text
    impact = response.json()["data"]
    return {**body, **{k: impact[k] for k in ("expires", "edit_token", "confirmed")}}


def batch(client, body, status=200):
    result = client.post(API + "/settings/batch", json=body)
    assert result.status_code == status, result.text
    return result.json().get("data")


def test_workspace_batch(client, db):
    from app.infrastructure.schema import settings, heads, libraries, receipts, events, changes
    from app.modules.notes.schema import versions
    from app.worker.main import run_once
    from test_notes import post

    nid = post(client, "/notes", title="history").json()["data"]["id"]
    path = API + "/notes/" + nid
    manual = []
    for i in range(4):
        n = client.get(path).json()["data"]
        result = client.put(path + "/content", json={
            "operation_id": uid(), "library_epoch": client.epoch, "library_id": n["library_id"],
            "edit_token": n["edit_token"], "base_content_hash": n["content_hash"],
            "base_revision": n["revision"], "writer_id": uid(), "client_seq": "1",
            "save_kind": "manual", "title": "history", "markdown": str(i)
        })
        manual.append(result.json()["data"]["snapshot_id"])
    with db.engine.begin() as c:
        c.execute(versions.update().where(versions.c.id == manual[0]).values(kind="before_restore"))

    def snapshot():
        with db.engine.connect() as c:
            return [c.execute(select(t)).all() for t in
                    (settings, heads, libraries, jobs, versions, receipts, events, changes)]

    before = snapshot()
    body = preview(client, dict(version_limit=1, ai_enabled=True, timezone="UTC"))
    bad = [*body["changes"][:-1], {**body["changes"][-1], "value": "wrong/timezone"}]
    batch(client, {**body, "changes": bad}, 422)
    batch(client, {**body, "confirmed": ["settings"]}, 409)
    assert snapshot() == before
    saved = batch(client, body)
    assert saved == batch(client, body)
    assert snapshot()[4] == before[4]
    assert saved["feature_state"]["ai"] and len(saved["job_ids"]) == 1
    assert run_once(db)
    with db.engine.connect() as c:
        assert set(c.scalars(select(versions.c.id))) == {manual[0], manual[3]}
    print("History", manual, "retained", [manual[0], manual[3]])
    batch(client, preview(client, {"ai_enabled": False}))
    batch(client, preview(client, {"ai_enabled": True}))
    client.headers["X-Feature-Version"] = saved["feature_state"]["version"]
    result = client.post(API + "/ai/questions", json={
        "operation_id": uid(), "library_epoch": client.epoch, "question": "test", "provider_id": uid()
    })
    assert result.status_code == 403 and result.json()["error"]["code"] == "AUTHORIZATION_CHANGED"


def test_old_jobs_and_permissions(client, db):
    import pytest
    from app.infrastructure.uow import internal
    from app.worker.queue import enqueue, claim, publish
    from app.worker.main import run_once
    from app.core.errors import Problem
    from app.main import create_app
    from fastapi.testclient import TestClient

    body = preview(client, {"ai_enabled": True})
    with TestClient(create_app(db.config, management=False)) as other:
        assert other.post(API + "/settings/batch", json=body).status_code == 403
        assert other.post(API + "/settings/preview", json=body).status_code == 403
    saved = batch(client, body)
    with TestClient(create_app(db.config, management=False)) as other:
        assert other.get(API + "/settings").json()["data"]["ai_enabled"]["value"]
    legacy = internal(db, client.epoch, lambda tx: enqueue(tx, "history_prune", {}, uid(), 1))
    assert run_once(db)
    with db.engine.connect() as c:
        assert c.scalar(select(jobs.c.last_error).where(jobs.c.id == legacy)) == "PREVIEW_CHANGED"
    client.headers["X-Feature-Version"] = saved["feature_state"]["version"]
    provider = client.post(API + "/providers", json={
        "operation_id": uid(), "library_epoch": client.epoch, "kind": "mock", "display_name": "test"
    }).json()["data"]
    result = client.post(API + "/providers/" + provider["id"] + "/test", json={
        "operation_id": uid(), "library_epoch": client.epoch, "expected_revision": "1"
    })
    assert result.status_code == 200, result.text
    job = claim(db)
    assert job["type"] == "provider_test"
    batch(client, preview(client, {"ai_enabled": False}))
    batch(client, preview(client, {"ai_enabled": True}))
    with pytest.raises(Problem, match="取消"):
        publish(db, job, lambda tx: {"result": "late"})
    assert claim(db) is None
