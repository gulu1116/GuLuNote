from unittest.mock import patch
from sqlalchemy import select
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.worker.jobs import enqueue, publish
from app.modules.ai.schema import providers, rules
from api_client import API, bootstrap, post
from settings_commands import batch, preview
from asset_commands import upload


def test_bootstrap_reports_the_same_sections_and_current_versions_as_catalog(client, db, sql_calls):
    from app.infrastructure.schema import heads
    from app.modules.catalog.schema import sections as roots
    from app.supervisor.inventory import HEAD

    with db.engine.connect() as conn:
        auth, tree = conn.execute(select(heads.c.authorization_version, heads.c.tree_revision)).one()
    sections = client.get(API + "/sections").json()["data"]["items"]
    assert sections
    sql_calls.clear()
    initial = bootstrap(client)
    assert initial["sections"] == sections
    assert initial["sections_ready"] and initial["capabilities"]["notes"]
    assert initial["authorization_version"] == str(auth)
    assert initial["tree_revision"] == str(tree)
    assert initial["schema_version"] == HEAD
    assert len([q for q in sql_calls if "alembic_version" in q or "library_heads" in q]) == 1

    with db.engine.begin() as conn:
        conn.execute(roots.delete())
    empty = bootstrap(client)
    assert empty["sections"] == []
    assert not empty["sections_ready"] and not empty["capabilities"]["notes"]


def test_setting_defaults_and_overrides_match_the_local_workspace(client, db):
    from app.infrastructure.schema import settings
    from app.modules import features

    with db.engine.connect() as conn:
        library = dict(db.identity(conn), timezone="Asia/Taipei")
        for enabled in (True, False):
            library["action_defaults"] = enabled
            local = features.local(conn, library, *features.DEFAULTS)
            assert local["timezone"] == "Asia/Taipei"
            assert local["projects_enabled"] is enabled
            assert all(local[key] is False for key in features.RECORDING)
            assert set(local) == set(features.DEFAULTS) - set(features.SCOPES)
            full = features.read(conn, library)[0]
            for key, value in local.items():
                assert features.setting(conn, library, key) == full[key]["value"] == value
        private = "rule_scope_" + uid()
        values = {"timezone": "UTC", "video_extensions": [], "writing_enabled": True, private: "grant"}
        conn.execute(settings.insert(), [
            dict(key=key, library_id=library["id"], value_json=value, revision=3)
            for key, value in values.items()
        ])
        local = features.local(conn, library, *values, *features.SCOPES)
        assert set(local) == set(values) - {private}
        full = features.read(conn, library)[0]
        assert private not in full
        for key, value in values.items():
            assert features.setting(conn, library, key) == value
            if key != private:
                assert local[key] == value
                assert full[key] == {"value": value, "source": "saved", "revision": "3"}


def test_local_values_follow_each_locked_write_and_rollback_without_reusing_another_library(db, sql_calls):
    from types import SimpleNamespace
    from app.modules import features

    with db.engine.connect() as conn:
        lib = db.identity(conn)
        tx = SimpleNamespace(conn=conn, lid=lib["id"])
        private = "rule_scope_" + uid()
        values = {"video_extensions": None, "version_limit": 5, private: {"checked": True}}
        sql_calls.clear()
        assert features.saved(conn, tx.lid, ()) == {}
        assert not sql_calls
        features.store(tx, values)
        assert features.saved(conn, tx.lid, values) == values
        assert features.saved(conn, uid(), values) == {}
        assert features.setting(conn, lib, "video_extensions") is None
        assert features.local(conn, lib, "version_limit", private) == {"version_limit": 5}
        save = conn.begin_nested()
        features.store(tx, {"version_limit": 17})
        assert features.setting(conn, lib, "version_limit") == 17
        assert features.read(conn, lib, enabled={}, verified=[])[0]["version_limit"]["revision"] == "2"
        save.rollback()
        assert features.saved(conn, tx.lid, [private, "version_limit", private]) == {
            private: {"checked": True}, "version_limit": 5,
        }
        assert features.read(conn, lib, enabled={}, verified=[])[0]["version_limit"] == {
            "value": 5, "revision": "1", "source": "saved",
        }


def test_local_reads_skip_unrequested_settings_and_authority(client, db):
    from sqlalchemy import event
    from app.infrastructure.schema import settings
    from app.modules import features

    with db.engine.connect() as conn:
        library = db.identity(conn)
        conn.execute(settings.insert(), [
            dict(library_id=library["id"], key=k, value_json=True, revision=2)
            for k in [*features.ACTIONS, *features.SCOPES, "rule_scope_" + uid()]
        ])
        counts = []
        event.listen(conn, "after_cursor_execute", lambda c, cur, *args: counts.append(cur.rowcount))
        assert features.local(conn, library, *features.SCOPES, "feature_epoch") == {}
        assert not counts
        assert features.local(conn, library, "clips_enabled", "projects_enabled", "ai_enabled") == {
            "clips_enabled": True, "projects_enabled": True,
        }
        assert counts == [2]


def test_permission_checks_match_host_settings_and_only_infer_rules_for_legacy_libraries(client, db):
    from sqlalchemy import event
    from ai_commands import rule_setup
    from app.infrastructure.schema import settings
    from app.infrastructure.uow import ReadContext
    from app.modules import features

    rule_setup(client, db)
    with db.engine.connect() as conn:
        tx = ReadContext(conn, db.identity(conn))
        calls = []
        event.listen(conn, "before_cursor_execute", lambda c, cur, sql, *args: calls.append(sql))

        def compare(expected, count):
            values, state = features.read(conn, tx.library)
            calls.clear()
            permissions = features.permissions(tx)
            assert permissions["automation"] is expected
            assert permissions["timezone"] == values["timezone"]["value"]
            for key in ("ai", "automation", "version", "verified"):
                assert permissions[key] == state[key]
            assert sum("FROM ai_automation_rules" in sql for sql in calls) == count

        compare(True, 0)
        conn.execute(settings.delete().where(
            settings.c.library_id == tx.lid, settings.c.key.in_([*features.SCOPES, "feature_epoch"])
        ))
        compare(True, 1)
        conn.execute(rules.update().where(rules.c.library_id == tx.lid).values(enabled=False))
        compare(False, 1)
        features.store(tx, {"feature_epoch": uid(), "ai_enabled": True, "timezone": "UTC"})
        compare(False, 0)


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
            tx = locked_tx(db, c)
            jid = enqueue(tx, "legacy", {"provider_id": pid, "revision": 1}, uid())
            c.execute(jobs.update().where(jobs.c.id == jid).values(type="provider_test", state="succeeded"))
        assert bootstrap(client)["capabilities"]["ai"]
        assert client.get(API + "/ai/connections").json()["data"]["connected"]
        assert not bootstrap(client)["capabilities"]["feature_state"]["automation"]
        assert client.get(API + "/providers").json()["data"]["items"][0]["verified"]
        assert client.get(API + "/ai/organization/rules").json()["data"]["items"][0]["enabled"] is False
        saved = batch(client, preview(client, {"automation_enabled": True}))
        assert saved["feature_state"]["ai"] and saved["feature_state"]["automation"]
        assert not client.get(API + "/ai/organization/rules").json()["data"]["items"][0]["enabled"]
        assert not call.called and not models.called


def test_legacy_settings_and_review_keep_their_own_validation_errors(client):
    path = API + "/settings"
    old = client.get(path).json()["data"]
    intent = dict(operation_id=uid(), library_epoch=client.epoch, expected_revision="0")
    invalid = client.put(path + "/timezone", json={**intent, "value": "invalid/zone"})
    assert invalid.status_code == 422 and invalid.json()["error"]["message"] == "Invalid timezone"
    for key, value in [("timezone", "Asia/Taipei"), ("version_limit", 15)]:
        result = client.put(path + "/" + key, json={**intent, "value": value})
        assert result.status_code == 409 and result.json()["error"] == dict(
            code="REVISION_CONFLICT", message="Keep your input and refresh before editing",
            retryable=False, details={"recovery": "refresh"},
        )
    payload = preview(client, {"timezone": "Asia/Taipei"})
    for route, mismatch, version in (
        ("preview", "Reconnect to the library", "Review permissions"),
        ("batch", "Export the draft before reconnecting", "Refresh permissions and confirm again"),
    ):
        data = payload.copy()
        if route == "preview":
            for key in ("expires", "edit_token", "confirmed"):
                del data[key]
        wrong = client.post(path + "/" + route, json={**data, "library_id": uid()})
        assert wrong.status_code == 409 and wrong.json()["error"]["message"] == mismatch
        stale = client.post(path + "/" + route, json={**data, "authorization_version": "0"})
        assert stale.status_code == 403 and stale.json()["error"]["message"] == version
    assert client.get(path).json()["data"] == old


def test_settings_commit_increments_each_saved_key_once_and_keeps_hidden_state(client, db, sql_calls):
    from app.infrastructure.schema import settings

    path = API + "/settings"
    first = batch(client, preview(client, {"timezone": "Asia/Taipei", "ai_enabled": True}))
    assert first["values"]["timezone"]["revision"] == "1"
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        conn.execute(settings.insert().values(
            library_id=lid, key="unrelated", value_json=["保留"], revision=5
        ))
    body = preview(client, dict(
        timezone="UTC", ai_enabled=False, video_extensions=[".mp4", ".mov"],
        attachment_max_bytes=456789, projects_enabled=False,
    ))
    sql_calls.clear()
    saved = batch(client, body)
    assert saved == batch(client, body)
    assert sum(q.startswith("INSERT INTO app_settings") for q in sql_calls) == 1
    assert sum("FROM app_settings" in q for q in sql_calls) == 2
    assert not any(q.startswith(("UPDATE ai_automation_rules ", "UPDATE ai_requests ", "UPDATE jobs "))
                   for q in sql_calls)
    values = saved["values"]
    assert client.get(path).json()["data"] == values
    assert values["timezone"]["revision"] == values["ai_enabled"]["revision"] == "2"
    assert values["video_extensions"] == dict(value=[".mp4", ".mov"], revision="1", source="saved")
    assert values["attachment_max_bytes"]["value"] == 456789
    assert values["projects_enabled"]["value"] is False and not saved["feature_state"]["ai"]
    with db.engine.connect() as conn:
        rows = {r.key: (r.value_json, r.revision) for r in conn.execute(select(settings))}
        assert rows["unrelated"] == (["保留"], 5)
        assert rows["feature_epoch"] == (client.epoch, 2)
        assert rows["automation_enabled"] == (False, 1)


def test_settings_recalculate_grants_with_one_snapshot_per_commit(client, db, sql_calls):
    from ai_commands import rule_setup
    from app.modules import features

    _, values, _ = rule_setup(client, db)
    another = dict(values, name="同一模型的第二条规则")
    assert post(client, "/ai/organization/rules", **another).is_success
    for change, enabled in (({"timezone": "Asia/Taipei"}, 2), ({"ai_enabled": False}, 0)):
        body = preview(client, change)
        sql_calls.clear()
        saved = batch(client, body)
        assert saved["feature_state"]["enabled_rules"] == enabled
        assert saved["feature_state"]["verified"] == [values["provider_id"]]
        for table in ("provider_configs", "ai_automation_rules"):
            assert sum(f"FROM {table}" in q for q in sql_calls) == 1
        with db.engine.connect() as conn:
            current, state = features.read(conn, db.identity(conn))
        assert saved["values"] == current and saved["feature_state"] == state
        assert batch(client, body) == saved


def test_workspace_batch(client, db):
    from app.infrastructure.schema import settings, heads, libraries, receipts, events, changes
    from app.modules.notes.schema import versions
    from app.worker.main import run_once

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
    for key in ("version_limit", "feature_epoch"):
        changed = [*body["changes"][:-1], {**body["changes"][0], "key": key}]
        batch(client, {**body, "changes": changed}, 422)
    batch(client, {**body, "confirmed": ["settings"]}, 409)
    assert snapshot() == before
    from app.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(db.config, management=False)) as second:
        seen = second.get(API + "/settings").json()["data"]
        assert seen["version_limit"]["value"] == 20 and not seen["ai_enabled"]["effective"]
        assert seen["timezone"]["value"] == "Asia/Shanghai"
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
    from app.worker.queue import claim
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
        publish(db, job, lambda tx, _: {"result": "late"})
    assert claim(db) is None


def test_history_requires_the_reviewed_set(client, db):
    from app.infrastructure.uow import internal
    from app.modules.notes import service, read as note_read, history_limit
    from app.modules.notes.schema import versions
    from app.worker.main import run_once

    nid = post(client, "/notes", title="candidate").json()["data"]["id"]

    def snapshot(tx):
        n = note_read.get(tx.conn, tx.lid, nid)
        return service.snapshot_version(tx, n, uid(), "manual")

    ids = [internal(db, client.epoch, snapshot) for _ in range(3)]
    body = preview(client, {"version_limit": 1})
    ids.append(internal(db, client.epoch, snapshot))
    batch(client, body, 409)
    assert client.get(API + "/settings").json()["data"]["version_limit"]["revision"] == "0"
    approved = batch(client, preview(client, {"version_limit": 1}))
    ids.append(internal(db, client.epoch, snapshot))
    internal(db, client.epoch, lambda tx: history_limit.rotate(tx, nid, 1))
    assert run_once(db)
    with db.engine.connect() as c:
        assert set(c.scalars(select(versions.c.id))) == set(ids)
        assert c.scalar(select(jobs.c.last_error).where(
            jobs.c.id == approved["job_ids"][0]
        )) == "PREVIEW_CHANGED"


def test_collection_target_is_not_reused(client):
    def create():
        return post(client, "/ai/collections", name="same", filters={"section": "work"}).json()["data"]

    first = create()
    assert post(client, "/ai/collections/" + first["id"] + "/delete",
                expected_revision=first["revision"]).status_code == 200
    second = create()
    items = client.get(API + "/ai/collections").json()["data"]["items"]
    assert second["id"] != first["id"]
    assert [item["id"] for item in items] == [second["id"]]
    assert not bootstrap(client)["capabilities"]["ai"]


def test_lan_batch_rejected(client, db):
    from app.main import create_app
    from app.infrastructure.runtime_gate import atomic_json
    from fastapi.testclient import TestClient

    signed = preview(client, {"version_limit": 5})
    status = db.config.root / "runtime/lan-status.json"
    with TestClient(create_app(db.config, lan=True), base_url="http://10.0.0.5") as lan:
        atomic_json(status, {"state": "running", "opening": uid()})
        try:
            lan.headers.update({"x-csrf-token": bootstrap(lan)["csrf_token"], "Origin": "http://10.0.0.5"})
            for path in ("/settings/preview", "/settings/batch"):
                result = lan.post(API + path, json=signed)
                assert result.status_code == 403 and result.json()["error"]["code"] == "LOCAL_ONLY"
            assert lan.get(API + "/settings").json()["data"]["version_limit"]["revision"] == "0"
        finally:
            atomic_json(status, {"state": "disabled"})
        assert lan.get(API + "/bootstrap").status_code == 403


def test_history_review_preserves_limit_and_rechecks_batches(client, db):
    from app.infrastructure.schema import settings
    from app.infrastructure.uow import internal
    from app.modules.notes import service, read as note_read
    from app.modules.notes.schema import versions
    from app.worker.main import run_once

    def snapshot(tx, nid, kind="manual"):
        return service.snapshot_version(tx, note_read.get(tx.conn, tx.lid, nid), uid(), kind)

    def remaining():
        with db.engine.connect() as conn:
            return set(conn.scalars(select(versions.c.id)))

    def stored():
        with db.engine.connect() as conn:
            return conn.execute(select(settings)).all()

    ids = sorted(post(client, "/notes", title=str(i)).json()["data"]["id"] for i in range(22))
    for nid in ids:
        for _ in range(2):
            internal(db, client.epoch, lambda tx: snapshot(tx, nid))
    protected = internal(db, client.epoch, lambda tx: snapshot(tx, ids[0], "before_restore"))
    first = batch(client, preview(client, {"version_limit": 1}))
    original = stored()
    assert len(first["job_ids"]) == 2
    with db.engine.connect() as conn:
        payloads = [conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == jid))
                    for jid in first["job_ids"]]
        assert [len(p["confirmed"]) for p in payloads] == [20, 2]
    internal(db, client.epoch, lambda tx: snapshot(tx, ids[0]))
    assert run_once(db) and run_once(db)
    assert len(remaining()) == 44 and protected in remaining()
    with db.engine.connect() as conn:
        assert conn.scalar(select(jobs.c.last_error).where(
            jobs.c.id == first["job_ids"][0])) == "PREVIEW_CHANGED"
    review = preview(client, {"version_limit": 1})
    batch(client, {**review, "confirmed": ["settings"]}, 409)
    internal(db, client.epoch, lambda tx: snapshot(tx, ids[0]))
    batch(client, review, 409)
    assert stored() == original and not run_once(db)
    approved = preview(client, {"version_limit": 1})
    before = remaining()
    result = batch(client, approved)
    assert result == batch(client, approved)
    assert len(result["job_ids"]) == 1
    assert first["feature_state"]["revision"] == result["feature_state"]["revision"]
    assert stored() == original and remaining() == before
    assert run_once(db) and not run_once(db)
    assert len(remaining()) == 23 and protected in remaining() and stored() == original
    print("22 notes, 20+2 jobs, changed batch paused; confirmed retry 45 -> 23, limit r1 unchanged")


def test_history_only_is_a_receipted_write_even_at_default(client, db):
    from app.core.errors import Problem
    from app.infrastructure.schema import heads, changes, events, receipts, settings
    from app.infrastructure.uow import internal
    from app.modules.notes import service, read as note_read
    from app.modules.notes.schema import versions
    from app.worker.main import run_once

    def snapshot():
        with db.engine.connect() as c:
            return [c.execute(select(t)).all() for t in
                    (heads, changes, events, receipts, settings, jobs, versions)]

    def fail_after_enqueue(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise Problem("TEST_FAILURE", "after enqueue", 503)

    nid = post(client, "/notes", title="default").json()["data"]["id"]
    for _ in range(21):
        internal(db, client.epoch, lambda tx: service.snapshot_version(
            tx, note_read.get(tx.conn, tx.lid, nid), uid(), "manual"))
    before = snapshot()
    for changeset in ({"version_limit": 20}, {"version_limit": 2, "timezone": "UTC"}):
        cmd = preview(client, changeset)
        with patch("app.modules.workspace_settings.enqueue", side_effect=fail_after_enqueue):
            batch(client, cmd, 503)
        assert snapshot() == before
    approved = preview(client, {"version_limit": 20})
    assert snapshot() == before
    result = batch(client, approved)
    after = snapshot()
    assert after[0][0].write_seq == before[0][0].write_seq + 1
    assert after[1] == before[1] and after[4] == before[4] == []
    assert len(after[3]) == len(before[3]) + 1 and len(after[5]) == 1
    assert result["values"]["version_limit"] == dict(value=20, revision="0", source="default")
    receipt = client.get(API + "/operations/" + approved["operation_id"],
                         params={"library_epoch": client.epoch}).json()["data"]
    assert receipt["state"] == "committed" and receipt["result"] == result
    assert batch(client, approved) == result and snapshot() == after
    assert run_once(db) and not run_once(db) and len(snapshot()[6]) == 20
    stale = preview(client, {"version_limit": 20})
    batch(client, preview(client, {"version_limit": 21}))
    changed = snapshot()
    batch(client, stale, 409)
    assert snapshot() == changed


def test_history_checks_live_attachment_pins_and_tied_dates(client, db):
    from app.core.types import content_hash
    from app.infrastructure.uow import locked_tx
    from app.modules.assets.schema import refs
    from app.modules.notes import history_limit, service, read as note_read
    from app.modules.notes.schema import versions

    nid = post(client, "/notes", title="history").json()["data"]["id"]
    aid = upload(client, nid)
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        note = note_read.get(conn, tx.lid, nid)
        note["markdown"] = f"![原件](asset:{aid})"
        note["content_hash"] = content_hash(note["title"], note["markdown"])
        ids = sorted(service.snapshot_version(tx, note, uid(), "manual") for _ in range(4))
        conn.execute(versions.update().where(versions.c.note_id == nid).values(created_at=now()))

    before = preview(client, {"version_limit": 1})
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        for kind in ("export", "draft", "pending_insert"):
            conn.execute(refs.insert().values(asset_id=aid, ref_kind=kind, ref_owner_id=uid()))
            history_limit.rotate(tx, nid, 3)
            entry = history_limit.plan(tx, 1)[nid]
            assert entry["protected"] == ids[::-1] and entry["remove"] == []
            if kind != "pending_insert":
                conn.execute(refs.delete().where(refs.c.asset_id == aid, refs.c.ref_kind == kind))
    batch(client, before, 409)
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        conn.execute(refs.delete().where(refs.c.asset_id == aid, refs.c.ref_kind == "pending_insert"))
        history_limit.rotate(tx, nid, 1)
        assert history_limit.plan(tx, 1)[nid]["remove"] == ids[-2::-1]
        history_limit.rotate(tx, nid, 3)
        assert set(conn.scalars(select(versions.c.id).where(versions.c.note_id == nid))) == set(ids[1:])
        assert set(conn.scalars(select(refs.c.ref_owner_id).where(
            refs.c.asset_id == aid, refs.c.ref_kind == "version"
        ))) == set(ids[1:])
