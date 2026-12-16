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
