from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import pytest
from sqlalchemy import select, update, func
from app.core.types import Empty, uid, now
from app.core.errors import Problem
from app.operations import transact
from app.infrastructure.schema import changes, jobs, heads
from app.worker.jobs import enqueue, enqueue_many, publish
from app.worker.queue import claim
from trash_commands import recycle
from library_state import snapshot


def test_library_reads_verify_on_the_selected_connection_and_release_it_on_failure(client, monkeypatch):
    database = client.app.state.db
    verify = database.verify_identity
    seen = []
    stale = False

    def observe(conn, library):
        seen.append((conn, conn.get_isolation_level()))
        with monkeypatch.context() as patch:
            if stale:
                patch.setitem(database.gate.original, "library_id", uid())
            verify(conn, library)

    monkeypatch.setattr(database, "verify_identity", observe)
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    children = f"/api/v1/folders/{root}/children"
    assert client.get(children).is_success
    assert client.get("/api/v1/sections").is_success
    stale = True
    assert client.get(children).status_code == 423
    assert [level for _, level in seen] == [
        "READ COMMITTED", "REPEATABLE READ", "READ COMMITTED", "REPEATABLE READ",
    ]
    assert all(conn.closed for conn, _ in seen)


def test_edit_reads_share_counters_and_preserve_missing_head_errors(client, db, monkeypatch, sql_calls):
    from api_client import post
    from app.infrastructure.schema import libraries, settings

    note = post(client, "/notes", title="快照").json()["data"]
    lid = note["library_id"]
    path = "/api/v1/notes/" + note["id"]
    bundles = "/api/v1/sync/note-bundles?note_ids="
    paths = (path, path + "/structure", "/api/v1/ai/organization/rules",
             "/api/v1/projects", "/api/v1/templates", bundles + note["id"])
    library = client.app.state.db
    verify = library.verify_identity
    seen = []
    stale = False

    def capture(conn, lib):
        assert conn.get_isolation_level() == "REPEATABLE READ"
        assert set(lib) == set(libraries.c.keys())
        seen.append(conn)
        with monkeypatch.context() as patch:
            if stale:
                patch.setitem(library.gate.original, "library_id", uid())
            verify(conn, lib)

    monkeypatch.setattr(library, "verify_identity", capture)
    for url in paths:
        sql_calls.clear()
        seen.clear()
        assert client.get(url).status_code == 200
        assert len(seen) == 1 and seen[0].closed
        queries = [q for q in sql_calls if "FROM libraries" in q or "FROM library_heads" in q]
        assert len(queries) == 1 and "authorization_version" in queries[0]

    with db.engine.begin() as conn:
        conn.execute(heads.delete().where(heads.c.library_id == lid))
    for url in paths:
        result = client.get(url)
        assert result.status_code == 409 and result.json()["error"]["code"] == "LIBRARY_EPOCH_CHANGED"
    empty = client.get(bundles + uid())
    assert empty.status_code == 200 and empty.json()["data"] == {"notes": [], "versions": [], "assets": []}
    with db.engine.begin() as conn:
        conn.execute(settings.insert().values(
            library_id=lid, key="templates_enabled", value_json=False, revision=1,
        ))
    denied = client.get("/api/v1/templates")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "FEATURE_DISABLED"
    with monkeypatch.context() as patch:
        patch.setitem(library.gate.original, "library_id", uid())
        assert client.get(path).status_code == 409
    stale = True
    assert client.get(path).status_code == 423
    assert all(conn.closed for conn in seen)


def test_edit_reads_keep_the_same_revision_during_a_concurrent_change(client, db, monkeypatch):
    from api_client import post
    from app.modules.notes.schema import notes

    note = post(client, "/notes", title="原文").json()["data"]
    detail = "/api/v1/notes/" + note["id"]
    original = client.get(detail).json()["data"]
    database = client.app.state.db
    verify = database.verify_identity

    def race(conn, library):
        verify(conn, library)
        with db.engine.begin() as writer:
            writer.execute(update(heads).where(heads.c.library_id == library["id"]).values(
                authorization_version=heads.c.authorization_version + 1,
                tree_revision=heads.c.tree_revision + 1,
            ))
            writer.execute(update(notes).where(notes.c.id == note["id"]).values(
                revision=notes.c.revision + 1, is_favorite=True,
            ))

    with monkeypatch.context() as patch:
        patch.setattr(database, "verify_identity", race)
        assert client.get(detail).json()["data"] == original
    after = client.get(detail).json()["data"]
    for key in ("revision", "tree_revision", "authorization_version"):
        assert int(after[key]) == int(original[key]) + 1
    assert after["is_favorite"] and after["edit_token"] != original["edit_token"]


def test_catalog_initialization_only_adds_missing_roots(db):
    from app.modules.catalog.schema import sections, folders, closure
    from app.modules.catalog.service import initialize

    def contents():
        with db.engine.connect() as conn:
            return {r.code: (r.root_folder_id, r.name, r.section_id, r.revision, r.depth)
                    for r in conn.execute(
                        select(sections.c.code, sections.c.root_folder_id, folders.c.name,
                               folders.c.section_id, folders.c.revision, closure.c.depth)
                        .join(folders, folders.c.id == sections.c.root_folder_id)
                        .join(closure, closure.c.descendant_id == folders.c.id)
                        .where(folders.c.section_id == sections.c.id, folders.c.is_root.is_(True),
                               closure.c.ancestor_id == folders.c.id)
                    )}

    expected = contents()
    assert {k: row[1] for k, row in expected.items()} == {
        "work": "工作", "study": "学习", "life": "生活", "inbox": "待整理",
    }
    with db.engine.begin() as conn:
        root = expected.pop("study")[0]
        conn.execute(closure.delete().where(closure.c.descendant_id == root))
        conn.execute(folders.delete().where(folders.c.id == root))
        conn.execute(sections.delete().where(sections.c.code == "study"))
    initialize(db)
    restored = contents()
    assert restored["study"][0] != root and restored["study"][3:] == (1, 0)
    assert {code: restored[code] for code in expected} == expected
    initialize(db)
    assert contents() == restored


def test_api_shutdown_releases_idle_connections_and_allows_reentry(db):
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(db.config, management=True)
    for _ in range(2):
        pool = app.state.db.engine.pool
        with TestClient(app) as client:
            assert client.get("/api/v1/bootstrap").status_code == 200
            assert pool.checkedin() > 0
        assert pool.checkedout() == pool.checkedin() == 0


def test_failed_app_initialization_releases_its_database(db, monkeypatch):
    from app.main import create_app

    _check_startup_cleanup(monkeypatch, lambda: create_app(db.config))


def test_failed_worker_initialization_releases_its_database(db, monkeypatch):
    from app.worker import main as worker

    monkeypatch.setattr(worker.Config, "load", lambda: db.config)
    _check_startup_cleanup(monkeypatch, worker.main)


def _check_startup_cleanup(monkeypatch, start):
    from app.infrastructure.db import Database

    pools = []
    verify = Database.verify

    def reject(instance):
        verify(instance)
        pools.append(instance.engine.pool)
        raise RuntimeError("invalid suite")

    monkeypatch.setattr(Database, "verify", reject)
    with pytest.raises(RuntimeError, match="invalid suite"):
        start()
    assert len(pools) == 1
    assert pools[0].checkedout() == pools[0].checkedin() == 0


def test_writes_and_replays_keep_each_locked_head_and_receipt_scope(db):
    from app.infrastructure.schema import receipts

    other, op, seq = uid(), uid(), 2**63
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        lid, epoch = lib["id"], lib["epoch"]
        conn.execute(heads.update().values(write_seq=seq, first_write_seq=None))
        conn.execute(heads.insert(), dict(library_id=other, tree_revision=6, last_change_seq=5, search_revision=4))
        foreign = select(heads).where(heads.c.library_id == other)
        untouched = conn.execute(foreign).one()
        conn.execute(receipts.insert(), [
            dict(library_id=library, epoch=generation, operation_id=op, request_hash="0"*64, route="probe",
                 local_only=False, http_status=200, response_json={"other": True})
            for library, generation in ((other, epoch), (lid, uid()))
        ])

    def action(tx):
        tx.bump_tree()
        return {"ok": True}

    cmd = Empty(operation_id=op, library_epoch=epoch)
    first = transact(db, cmd, "probe", action, status=201)
    replay = transact(db, cmd, "probe", action)
    assert not first.replayed and replay.replayed
    assert first.status == replay.status == 201 and first.data == replay.data == {"ok": True}
    with db.engine.connect() as conn:
        assert conn.execute(foreign).one() == untouched
        row = conn.execute(select(heads).where(heads.c.library_id == lid)).one()
        assert row.write_seq == row.first_write_seq == seq + 1
        assert conn.scalar(select(func.count()).select_from(receipts).where(receipts.c.operation_id == op)) == 3


@pytest.mark.parametrize("upload", [False, True])
def test_repeat_uses_the_guarded_object_only_for_the_same_route(client, sql_calls, upload):
    from api_client import data, expected, post

    sections = data(client.get("/api/v1/sections"))["items"]
    folder = next(s["root_folder_id"] for s in sections if s["code"] == "work")
    first, other = [data(post(client, "/notes", title=name, folder_id=folder)) for name in ("A", "B")]
    if upload:
        def start(note):
            return data(post(client, "/uploads", note_id=note["id"], category="attachment",
                             file_name="x.txt", expected_bytes=4))["upload_id"]

        old, new = start(first), start(other)
        client.put(f"/api/v1/uploads/{old}/body", content=b"data", headers={
            "x-library-epoch": client.epoch, "content-type": "application/octet-stream",
        }).raise_for_status()
        method, route = "POST", "/api/v1/uploads/{}/complete"
        body = dict(library_epoch=client.epoch, operation_id=uid())
    else:
        old, new = first["id"], other["id"]
        method, route = "PUT", "/api/v1/notes/{}/favorite"
        body = dict(expected(first), value=True)

    def send(id):
        return client.request(method, route.format(id), json=body)

    saved = data(send(old))
    sql_calls.clear()
    again = send(old)
    assert again.headers["X-Operation-Replayed"] == "true" and data(again) == saved
    assert sum("FROM notes " in stmt for stmt in sql_calls) == 1
    assert sum("FROM uploads" in stmt for stmt in sql_calls) == int(upload)
    assert send(new).json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    assert recycle(client, "note", first["id"], "1" if upload else "2").status_code == 200
    for target in old, new:
        assert send(target).json()["error"]["code"] == "NOTE_DELETED"


def test_atomic_replay_and_epoch(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]
    cmd = Empty(operation_id=uid(), library_epoch=epoch)

    def action(tx):
        tx.change("probe", uid(), 1)
        return {"ok": True}

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: transact(db, cmd, "probe", action), range(8)))
    assert sum(not r.replayed for r in results) == 1
    assert all(r.data == {"ok": True} and r.epoch == epoch for r in results)
    committed = snapshot(db)
    with db.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(changes)) == 1
        assert c.scalar(select(heads.c.last_change_seq)) == 1
    with pytest.raises(Problem) as conflict:
        transact(db, cmd, "changed", action)
    assert conflict.value.code == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    with pytest.raises(Problem) as changed:
        transact(db, cmd.model_copy(update={"edit_token": "different"}), "probe", action)
    assert changed.value.code == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    cmd.library_epoch = uid()
    with pytest.raises(Problem) as stale:
        transact(db, cmd, "probe", action)
    assert stale.value.code == "LIBRARY_EPOCH_CHANGED"
    assert snapshot(db) == committed


def test_internal_receipt_is_not_an_http_result(client, db):
    cmd = Empty(operation_id=uid(), library_epoch=client.epoch)
    for route in ("/notes", "POST notes", "POST "):
        with pytest.raises(Problem) as invalid:
            transact(db, cmd, route, lambda tx: pytest.fail("invalid route executed"))
        assert invalid.value.code == "INVALID_ROUTE"
    transact(db, cmd, "probe", lambda tx: {"internal": True})
    result = client.get("/api/v1/operations/" + cmd.operation_id, params={"library_epoch": client.epoch})
    assert result.json()["data"] == {"state": "unknown"}
    conflict = client.post("/api/v1/notes", json=cmd.model_dump(exclude_unset=True))
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"


def test_http_atomic_replay_and_epoch(client, db):
    command = dict(operation_id=uid(), library_epoch=client.epoch, title="original")
    url = "/api/v1/notes"
    lookup = "/api/v1/operations/" + command["operation_id"]
    params = {"library_epoch": client.epoch}
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: client.post(url, json=command), range(8)))
    assert all(r.status_code == 200 for r in replies)
    assert sorted(r.headers["X-Operation-Replayed"] for r in replies) == ["false"] + ["true"] * 7
    original = replies[0].json()["data"]
    assert all(r.json()["data"] == original for r in replies)
    committed = snapshot(db)
    assert len(committed["notes"]) == len(committed["changes"]) == 1
    receipt, = committed["operation_receipts"]
    assert receipt.route == "POST /notes" and receipt.operation_id == command["operation_id"]
    for change, code in [
        ({"title": "changed"}, "IDEMPOTENCY_PAYLOAD_MISMATCH"),
        ({"library_epoch": uid()}, "LIBRARY_EPOCH_CHANGED"),
    ]:
        rejected = client.post(url, json={**command, **change})
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == code
    assert client.get(lookup, params=params).json()["data"] == {
        "state": "committed", "status": 200, "result": original,
    }
    assert snapshot(db) == committed

    assert recycle(client, "note", original["id"], "1").status_code == 200
    hidden = snapshot(db)
    for result in (client.get(lookup, params=params), client.post(url, json=command)):
        assert result.status_code == 410 and "data" not in result.json()
    assert snapshot(db) == hidden


def test_batch_jobs_preserve_first_payload_and_return_order(db):
    from app.infrastructure.uow import locked_tx

    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        old = enqueue(tx, "probe", {"n": 0}, "old")
        entries = [({"n": i}, key) for i, key in enumerate(["new", "old", "new", "other"], 1)]
        assert enqueue_many(tx, "probe", []) == []
        ids = enqueue_many(tx, "probe", iter(entries), max_attempts=1)
        assert ids[0] == ids[2] and ids[1] == old and len(set(ids)) == 3
        assert enqueue_many(tx, "probe", entries) == ids
        assert enqueue(tx, "probe", {}, "other") == ids[3]
        rows = conn.execute(select(jobs).where(jobs.c.id.in_(ids))).mappings()
        assert {r["id"]: (r["payload_json"], r["max_attempts"]) for r in rows} == {
            old: ({"n": 0}, 3), ids[0]: ({"n": 1}, 1), ids[3]: ({"n": 4}, 1),
        }


def test_debounced_enqueue_refreshes_only_pending_jobs(db, monkeypatch):
    from app.infrastructure.uow import locked_tx
    from app.worker import jobs as writer

    timestamp, delay = now(), timedelta(seconds=15)
    monkeypatch.setattr(writer, "now", lambda: timestamp)
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        entries = [({"n": i}, uid()) for i in range(5)]
        first = enqueue_many(tx, "probe", entries[:3], debounce=delay)
        conn.execute(update(jobs).where(jobs.c.id == first[0]).values(state="cancelled"))
        conn.execute(update(jobs).where(jobs.c.id == first[1]).values(state="running"))
        timestamp += timedelta(seconds=3)
        ids = enqueue_many(tx, "probe", entries + [({"n": 8}, entries[3][1])], debounce=delay)
        assert ids[:3] == first and ids[-1] == ids[3]
        rows = {r.id: r for r in conn.execute(select(jobs).where(jobs.c.id.in_(ids)))}
        assert [rows[k].state for k in ids[:5]] == ["cancelled", "running", *["pending"] * 3]
        for i, key in enumerate(ids[:5]):
            assert rows[key].payload_json == {"n": i}
            assert rows[key].run_after == timestamp + timedelta(seconds=12 if i < 2 else 15)


def _claim_probe(db):
    with db.engine.connect() as conn:
        epoch = db.identity(conn)["epoch"]
    transact(
        db, Empty(operation_id=uid(), library_epoch=epoch), "job",
        lambda tx: {"id": enqueue(tx, "probe", {}, uid())},
    )
    return claim(db)


@pytest.mark.parametrize("change", ["owner", "claim", "attempt", "type", "removed", "no_expiry", "no_token"])
def test_worker_rejects_a_reassigned_or_removed_lease(db, change):
    from app.worker.queue import fail, renew

    job = _claim_probe(db)
    condition = jobs.c.id == job["id"]
    with db.engine.begin() as conn:
        if change == "removed":
            conn.execute(jobs.delete().where(condition))
        elif change == "claim":
            job = dict(job, library_id=uid())
        elif change == "no_token":
            conn.execute(update(jobs).where(condition).values(lease_token=None))
            job = dict(job, lease_token=None)
        else:
            values = {
                "owner": {"library_id": uid()},
                "attempt": {"attempt": job["attempt"] + 1},
                "type": {"type": "thumbnail"},
                "no_expiry": {"lease_until": None},
            }
            conn.execute(update(jobs).where(condition).values(**values[change]))
        original = conn.execute(select(jobs).where(condition)).first()

    def stale(tx, *args):
        pytest.fail("The previous worker must not run the write callback")

    assert not renew(db, job)
    with pytest.raises(Problem) as stale_lease:
        publish(db, job, stale)
    assert stale_lease.value.code == "LEASE_LOST"
    fail(db, job, "late")
    with db.engine.connect() as conn:
        assert conn.execute(select(jobs).where(condition)).first() == original


def test_renew_keeps_the_lease_and_local_checks_omit_payloads(db, monkeypatch):
    from app.infrastructure.uow import internal
    from app.worker.jobs import fenced
    from app.worker.queue import renew

    job = _claim_probe(db)
    stamp = job["heartbeat_at"] + timedelta(seconds=1)
    monkeypatch.setattr("app.worker.queue.now", lambda: stamp)
    assert renew(db, job)
    row, state = internal(db, job["epoch"], lambda tx: fenced(tx, job))
    assert state == {} and row["lease_until"] == stamp + timedelta(seconds=60)
    assert "payload_json" not in row and "result_json" not in row


def test_publish_rechecks_expiry_after_waiting_for_the_lease_row(db, monkeypatch):
    from threading import Event
    from sqlalchemy import event

    job = _claim_probe(db)
    stamp = job["lease_until"] - timedelta(seconds=1)
    monkeypatch.setattr("app.worker.jobs.now", lambda: stamp)
    waiting = Event()

    def observe(conn, cursor, query, *args):
        if "jobs.lease_until" in query and "FOR UPDATE" in query:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        event.listen(db.engine, "before_cursor_execute", observe)
        try:
            with db.engine.begin() as blocker:
                blocker.execute(select(jobs.c.id).where(jobs.c.id == job["id"]).with_for_update())
                future = pool.submit(publish, db, job, lambda *args: {"late": True})
                assert waiting.wait(5)
                stamp = job["lease_until"]
            with pytest.raises(Problem) as expired:
                future.result(5)
        finally:
            event.remove(db.engine, "before_cursor_execute", observe)
    assert expired.value.code == "LEASE_LOST"


def test_rollback_and_fencing(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]

    def broken(tx):
        tx.change("probe", uid(), 1)
        raise ValueError("rollback")

    with pytest.raises(ValueError):
        transact(db, Empty(operation_id=uid(), library_epoch=epoch), "bad", broken)
    with db.engine.connect() as c:
        assert c.scalar(select(heads.c.last_change_seq)) == 0
    transact(
        db,
        Empty(operation_id=uid(), library_epoch=epoch),
        "job",
        lambda tx: {"id": enqueue(tx, "probe", {}, uid())},
    )
    old = claim(db)
    with db.engine.begin() as c:
        c.execute(
            update(jobs)
            .where(jobs.c.id == old["id"])
            .values(lease_until=now() - timedelta(seconds=1))
        )
    new = claim(db)
    with pytest.raises(Problem):
        publish(db, old, lambda tx, _: {})
    publish(db, new, lambda tx, _: {"done": True})


def test_expired_claims_keep_per_job_times_retries_and_lock_boundaries(db, monkeypatch):
    from sqlalchemy import event
    from app.infrastructure.uow import locked_tx
    from app.worker import queue

    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        *expired, held, live, old = enqueue_many(tx, "probe", [({}, uid()) for _ in range(263)])
        stamp, token = now(), uid()
        conn.execute(update(jobs).values(
            state="running", attempt=1, lease_token=token, lease_until=stamp - timedelta(seconds=1)
        ))
        conn.execute(update(jobs).where(jobs.c.id.in_(expired[::3])).values(type="ai_analysis"))
        conn.execute(update(jobs).where(jobs.c.id.in_(expired[1::3])).values(attempt=3))
        conn.execute(update(jobs).where(jobs.c.id == live).values(lease_until=stamp + timedelta(seconds=9)))
        conn.execute(update(jobs).where(jobs.c.id == old).values(epoch=uid()))

    writes, tick = [], iter(range(1000))
    monkeypatch.setattr(queue, "now", lambda: stamp + timedelta(microseconds=next(tick)))
    event.listen(db.engine, "before_cursor_execute", lambda c, cur, q, *a: writes.append(q))
    with db.engine.connect() as other:
        other.execute(select(jobs.c.id).where(jobs.c.id == held).with_for_update()).one()
        claimed = claim(db)
    with db.engine.connect() as conn:
        rows = {r.id: r for r in conn.execute(select(jobs))}
    for jid in (held, live, old):
        assert rows[jid].state == "running" and rows[jid].lease_token == token
    retry = expired[2::3]
    first = min(retry, key=lambda jid: rows[jid].run_after)
    assert claimed["id"] == first and claimed["attempt"] == 2 and claimed["lease_token"] != token
    assert sorted(rows[jid].run_after for jid in expired) == [
        stamp + timedelta(microseconds=i) for i in range(1, len(expired) + 1)
    ]
    for i, jid in enumerate(expired):
        row = rows[jid]
        assert row.last_error == "LEASE_EXPIRED"
        if jid != first:
            assert row.lease_token is None
            assert row.state == ("needs_confirmation", "failed", "retry_wait")[i % 3]
    updates = [q for q in writes if q.lstrip().startswith("UPDATE ") and "jobs" in q]
    assert 2 <= len(updates) <= 3


def test_expired_ai_jobs_need_confirmation_even_with_attempts_left(db):
    from app.infrastructure.uow import locked_tx

    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        for kind, attempts in (("ai_question", 3), ("ai_analysis", 1), ("thumbnail", 1)):
            jid = enqueue(tx, "probe", {}, kind, attempts)
            conn.execute(update(jobs).where(jobs.c.id == jid).values(
                state="running", type=kind, attempt=1, lease_token=uid(),
                lease_until=now() - timedelta(seconds=1),
            ))
    assert claim(db) is None
    with db.engine.connect() as conn:
        rows = conn.execute(select(jobs).where(jobs.c.library_id == tx.lid)).mappings().all()
        assert {row["type"]: row["state"] for row in rows} == {
            "ai_question": "needs_confirmation", "ai_analysis": "needs_confirmation",
            "thumbnail": "failed",
        }
        assert all(row["last_error"] == "LEASE_EXPIRED" and row["lease_token"] is None for row in rows)


def test_background_registration_keeps_api_hook_order(client):
    from unittest.mock import patch
    from api_client import post
    from note_commands import edit
    from app.modules.notes import history
    from app.modules.ai import automation, service as ai, withdrawal
    from app.modules.assets import service as assets
    from app.modules.captures import inline
    from app.modules.notes import service as notes
    from app.modules.search import indexing
    from app.modules.tasks import service as tasks
    from app.modules.writing import service as writing
    from app.worker.main import load_handlers
    from app.worker.registry import handlers

    original = handlers.copy()
    assert original["ai_auto_prepare"] is ai.run_prepare
    for api in (False, True, False):
        load_handlers(api=api)
        assert handlers == original
        assert notes.save_hooks == [indexing.index, assets.saved, automation.on_save, inline.saved]
        note = post(client, "/notes", title="注册顺序").json()["data"]
        with patch.object(history, "add_refs", wraps=history.add_refs) as record:
            edit(client, note, "手动保存", save_kind="manual")
        version, = client.get("/api/v1/notes/" + note["id"] + "/versions").json()["data"]["items"]
        record.assert_called_once()
        assert record.call_args.args[1:] == ("version", version["id"], set())
        assert notes.delete_hooks == [
            indexing.remove, tasks.note_deleted, assets.deleted, writing.deleted,
            withdrawal.delete_notes,
        ]


def test_security(client):
    assert client.get("/api/v1/health/ready").status_code == 200
    assert client.get("/api/v1/bootstrap", headers={"host": "attacker.invalid"}).status_code == 403
    assert (
        client.post(
            "/api/v1/jobs/" + uid() + "/cancel", json={}, headers={"origin": "https://evil.invalid"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/jobs/" + uid() + "/cancel", json={}, headers={"x-csrf-token": ""}
        ).status_code
        == 403
    )


def test_counter_bounds():
    from pydantic import TypeAdapter, ValidationError
    from app.core.types import Counter

    adapter = TypeAdapter(Counter)
    assert adapter.validate_python("18446744073709551615") == "18446744073709551615"
    for value in ["18446744073709551616", "-1", "01", 1]:
        with pytest.raises(ValidationError):
            adapter.validate_python(value)


def test_runtime_json_writers_do_not_share_temporary_files(tmp_path, monkeypatch):
    import json
    import threading
    from app.infrastructure import runtime_gate
    from app.platform import files

    barrier = threading.Barrier(2)
    original = files.durable_replace

    def simultaneous(source, destination):
        barrier.wait(timeout=5)
        return original(source, destination)

    monkeypatch.setattr(files, "durable_replace", simultaneous)
    path = tmp_path / "status.json"
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda n: runtime_gate.atomic_json(path, {"writer": n}), [1, 2]))
    assert json.loads(path.read_text()) in [{"writer": 1}, {"writer": 2}]
    assert not list(tmp_path.glob("*.tmp"))


def test_concurrent_session_key_initialization(tmp_path):
    from app.infrastructure.runtime_gate import session_secret

    (tmp_path / "runtime").mkdir()
    (tmp_path / "secrets").mkdir()
    with ThreadPoolExecutor(8) as pool:
        keys = list(pool.map(lambda _: session_secret(tmp_path), range(20)))
    assert len(set(keys)) == 1 and len(keys[0]) == 32
    key = tmp_path / "secrets/session.key"
    if __import__("os").name == "nt":
        import win32api
        import win32con
        import win32security as security

        token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            current = security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])
        finally:
            win32api.CloseHandle(token)
        descriptor = security.GetNamedSecurityInfo(str(key), security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION)
        acl = descriptor.GetSecurityDescriptorDacl()
        assert {security.ConvertSidToStringSid(acl.GetAce(i)[2]) for i in range(acl.GetAceCount())} == {current, "S-1-5-18"}
    else:
        assert key.stat().st_mode & 0o777 == 0o600
    key.write_bytes(b"broken")
    with pytest.raises(ValueError, match="密钥文件损坏"):
        session_secret(tmp_path)
    assert key.read_bytes() == b"broken"


def test_missing_asset_is_not_html_and_storage_error_is_actionable(db, tmp_path):
    import errno
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.main import create_app

    (tmp_path / "index.html").write_text("<p>application shell</p>")
    app = create_app(replace(db.config, front=tmp_path))

    @app.get("/api/v1/review/storage-full")
    def fail_storage():
        raise OSError(errno.ENOSPC, "synthetic failure", "/private/path")

    app.router.routes.insert(0, app.router.routes.pop())
    with TestClient(app) as client:
        assert client.get("/notes/example").status_code == 200
        assert client.get("/assets/missing.jpg").status_code == 404
        assert client.get("/missing.js").status_code == 404
        assert client.get("/", headers={"host": "[malformed"}).status_code == 403
        response = client.get("/api/v1/review/storage-full")
        assert response.status_code == 507
        assert response.json()["error"]["code"] == "STORAGE_FULL"
        assert response.json()["error"]["request_id"]
        assert "/private/path" not in response.text
