from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.core.types import uid
from app.infrastructure.schema import events, jobs, heads
from app.main import create_app
from app.infrastructure.runtime_gate import atomic_json


def test_single_row_reads_keep_library_and_entry_filters(client, sql_calls):
    import pytest
    from app.core.errors import Problem
    from app.infrastructure.db import library_row
    from app.infrastructure.uow import ReadContext
    from app.modules.catalog.schema import sections

    with client.app.state.db.read_library() as (conn, lib):
        row = conn.execute(select(sections).limit(1)).mappings().one()
        ctx = ReadContext(conn, lib)
        sql_calls.clear()
        assert ctx.require_row(sections, row["id"], "missing") == row
        assert library_row(conn, uid(), sections, row["id"]) is None
        with pytest.raises(Problem) as rejected:
            ctx.require_row(sections, row["id"], "missing", sections.c.code != row["code"])
        assert (rejected.value.code, rejected.value.status, str(rejected.value)) == (
            "NOT_FOUND", 404, "missing",
        )
        keys = (sections.c.root_folder_id, sections.c.code)
        short = ctx.require_row(sections, row["id"], "missing", columns=keys)
        assert list(short) == ["root_folder_id", "code"]
        assert short[sections.c.code] == row["code"]
        assert len(sql_calls) == 4


def test_library_row_binds_current_ids_filters_and_projections(db):
    from sqlalchemy import literal, update
    from app.infrastructure.db import library_row
    from app.modules.catalog.schema import sections

    c = sections.c
    with db.engine.connect() as conn:
        a, b = conn.execute(select(sections).limit(2)).mappings().all()
        lid = a["library_id"]
        for row in (a, b, a):
            key, code = row["id"], row["code"]
            fields = (c.code, literal(key).label("requested"))
            hit = library_row(conn, lid, sections, key, c.code == code, columns=fields)
            assert hit == {"code": code, "requested": key}
            assert library_row(conn, lid, sections, key, c.code != code, columns=fields) is None
            assert library_row(conn, uid(), sections, key) is None
            assert library_row(conn, lid, sections, key) == row

        with conn.begin_nested() as savepoint:
            conn.execute(update(sections).where(c.id == key).values(code="working"))
            assert library_row(conn, lid, sections, key)[c.code] == "working"
            savepoint.rollback()
        assert library_row(conn, lid, sections, key)[c.code] == code


def test_locked_signer_has_the_original_scope_and_expires_with_the_transaction(db, sql_calls):
    import pytest
    from app.core.errors import Problem
    from app.infrastructure.edit import proof_factory
    from app.infrastructure.uow import locked_tx

    with db.engine.connect() as conn:
        with conn.begin():
            tx = locked_tx(db, conn)
            row = dict(id=uid(), revision=2)
            original = proof_factory(db, conn, tx.library)("task", row, ["范围"])
            sql_calls.clear()
            assert tx.sign("task", row, ["范围"]) == original
            assert tx.sign("note", row, ["范围"])["edit_token"] != original["edit_token"]
            assert tx.sign("task", row, [])["edit_token"] != original["edit_token"]
            assert not sql_calls
            tx.head["authorization_version"] += 1
            with pytest.raises(Problem, match="Refresh the library"):
                tx.sign("task", row, ["范围"])
            tx.head["authorization_version"] -= 1
        with conn.begin():
            assert proof_factory(db, conn, tx.library)("task", row, ["范围"]) == original
            with pytest.raises(Problem, match="Refresh the library"):
                tx.sign("task", row, ["范围"])


def test_savepoint_restores_changes_and_the_authorization_bound_to_the_signer(db):
    import pytest
    from app.core.errors import Problem
    from app.infrastructure.schema import changes
    from app.infrastructure.uow import locked_tx

    with db.engine.connect() as conn:
        tx = locked_tx(db, conn)
        start = tx.head.copy()
        row = dict(id=uid(), revision=1)
        original = tx.sign("note", row, [])
        with pytest.raises(Problem, match="Refresh the library"):
            with tx.savepoint():
                tx.change("note", row["id"], 1)
                tx.bump_tree()
                tx.head["authorization_version"] += 1
                tx.sign("note", row, [])
        assert tx.head == start
        assert tx.sign("note", row, []) == original
        with tx.savepoint():
            tx.change("note", row["id"], 2)
        seq = start["last_change_seq"] + 1
        assert tx.head["last_change_seq"] == seq
        assert conn.execute(select(changes.c.seq, changes.c.revision).where(
            changes.c.entity_id == row["id"])).all() == [(seq, 2)]
        tx.head["authorization_version"] += 1
        with pytest.raises(Problem, match="Refresh the library"):
            tx.sign("note", row, [])


def test_protection(db):
    def counts():
        with db.engine.connect() as conn:
            return (
                conn.scalar(select(heads.c.write_seq)),
                conn.scalar(select(func.count()).select_from(jobs)),
                conn.scalar(select(func.count()).select_from(events)),
            )

    root = db.config.root
    lan = root / "runtime/lan-status.json"
    before = counts()
    with TestClient(create_app(db.config, lan=True), base_url="http://10.0.0.5") as client:
        atomic_json(lan, {"state": "running", "opening": uid()})
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers.update({"x-csrf-token": boot["csrf_token"], "Origin": "http://10.0.0.5"})
        for path in [
            "runtime/lan",
            "restore",
            "providers",
            f"providers/{uid()}/credentials",
            f"providers/{uid()}/test",
            "deletions",
            "trash/previews",
            "ai/organization/rules",
        ]:
            result = client.post(
                "/api/v1/" + path,
                json={
                    "library_epoch": boot["library_epoch"],
                    "operation_id": uid(),
                    "preview_token": uid(),
                },
            )
            assert result.status_code == 403 and result.json()["error"]["code"] == "LOCAL_ONLY"
        assert client.put("/api/v1/settings/timezone", json={}).status_code == 403
        atomic_json(lan, {"state": "disabled"})
        assert client.get("/api/v1/bootstrap").status_code == 403
    assert counts() == before

    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers["x-csrf-token"] = boot["csrf_token"]
        epoch = boot["library_epoch"]
        req = {"library_epoch": epoch, "operation_id": uid(), "title": "one"}
        url = "/api/v1/operations/" + req["operation_id"] + "?library_epoch=" + epoch
        assert client.get(url).json()["data"] == {"state": "unknown"}
        created = client.post("/api/v1/notes", json=req)
        assert created.status_code == 200, created.text
        note = created.json()["data"]["id"]
        assert client.get(url).json()["data"]["result"] == created.json()["data"]
        assert client.post("/api/v1/notes", json=req).headers["X-Operation-Replayed"] == "true"
        for change in ({"folder_id": None}, {"markdown": ""}):
            mismatch = client.post("/api/v1/notes", json={**req, **change})
            assert mismatch.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        assert counts() == (before[0] + 1, before[1], before[2] + 1)
        task = client.post("/api/v1/tasks", json={**req, "operation_id": uid()}).json()["data"]
        before = counts()
        for method, path, data in [
            ("PUT", f"notes/{note}/title", {"title": "stale"}),
            ("POST", f"notes/{note}/move", {"target_folder_id": uid()}),
            ("PUT", f"notes/{note}/tags", {"tag_ids": []}),
            ("POST", f"tasks/{task['id']}/delete", {}),
            ("PUT", "settings/version_limit", {"value": 1}),
        ]:
            result = client.request(
                method,
                "/api/v1/" + path,
                json={
                    "operation_id": uid(),
                    "library_epoch": epoch,
                    "expected_revision": "1",
                    **data,
                },
            )
            assert result.status_code == 409, result.text
        assert counts() == before


def test_original_read(db):
    from app.core.types import now
    from app.infrastructure.schema import libraries, receipts
    from app.modules.tasks.schema import tasks, task_links
    from sqlalchemy import update

    with TestClient(create_app(db.config, management=True)) as client:

        def connect():
            boot = client.get("/api/v1/bootstrap").json()["data"]
            client.headers["x-csrf-token"] = boot["csrf_token"]
            assert boot["capabilities"]["edit_token_v1"]
            return {"library_id": boot["library_id"], "library_epoch": boot["library_epoch"]}

        def write(path, data, method="PUT", code=200):
            resp = client.request(method, "/api/v1/" + path, json=data)
            assert resp.status_code == code, (path, resp.text)
            return resp.json()["data" if code == 200 else "error"]

        def get(path):
            return client.get("/api/v1/" + path).json()["data"]

        def watermark():
            with db.engine.connect() as conn:
                return (
                    tuple(conn.execute(select(heads)).one()),
                    conn.scalar(select(func.count()).select_from(receipts)),
                    conn.scalar(select(func.count()).select_from(events)),
                )

        origin = connect()
        a, b, c = [
            write("notes", {**origin, "operation_id": uid(), "title": "same"}, "POST")
            for _ in range(3)
        ]
        notes = [a["id"], b["id"]]
        t = write(
            "tasks",
            {
                **origin,
                "operation_id": uid(),
                "title": "paired",
                "note_ids": notes,
                "due_date": "2026-12-16",
            },
            "POST",
        )
        path = "tasks/" + t["id"]
        complete = path + "/completion"
        row = next(r for r in get("tasks")["items"] if r["id"] == t["id"])
        assert row["edit_token"] == t["edit_token"]
        req = {
            **origin,
            "operation_id": uid(),
            "expected_revision": "1",
            "edit_token": t["edit_token"],
            "completed": True,
        }
        first = watermark()
        legacy = {"library_epoch": origin["library_epoch"], "expected_revision": "1"}
        write(
            path, {**legacy, "operation_id": uid(), "title": "old", "note_ids": notes[:1]}, code=409
        )
        write(complete, {**legacy, "operation_id": uid(), "completed": True}, code=409)
        with TestClient(create_app(db.config, management=True)) as restart:
            after = restart.get("/api/v1/tasks").json()["data"]["items"]
            original = next(r for r in after if r["id"] == t["id"])
            assert original == row and not original["completed_at"]
        assert watermark() == first
        for token in [None, "tampered", a["edit_token"]]:
            write(complete, {**req, "edit_token": token}, code=409)
        for ids in ([], notes[:1], [a["id"], c["id"]]):
            write(
                path,
                {k: v for k, v in dict(req, title="bad", note_ids=ids).items() if k != "completed"},
                code=409,
            )
        assert watermark() == first
        result = write(complete, req)
        assert result["revision"] == "2" and set(result["note_ids"]) == set(notes)
        committed = watermark()
        assert committed[2] == first[2] + 1
        assert write(complete, req) == result
        assert (
            write(complete, {**req, "edit_token": result["edit_token"]}, code=409)["code"]
            == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        )
        assert watermark() == committed
        assert (
            write(
                complete,
                {
                    **req,
                    "operation_id": uid(),
                    "edit_token": result["edit_token"],
                    "expected_revision": "2",
                },
            )
            == result
        )
        assert watermark()[2] == committed[2]
        note = "notes/" + a["id"]
        bundle = get("sync/note-bundles?note_ids=" + a["id"])["notes"][0]
        assert get(note)["edit_token"] == bundle["edit_token"] == a["edit_token"]
        save = {
            **origin,
            "operation_id": uid(),
            "edit_token": a["edit_token"],
            "base_content_hash": a["content_hash"],
            "base_revision": "1",
            "save_kind": "auto",
            "client_seq": "1",
            "writer_id": uid(),
            "title": "same",
            "markdown": "A",
        }
        content = note + "/content"
        saved = write(content, save)
        retry = get(
            "operations/" + save["operation_id"] + "?library_epoch=" + origin["library_epoch"]
        )
        assert retry["result"] == saved == write(content, save)
        second = {
            **save,
            "edit_token": saved["edit_token"],
            "base_revision": saved["revision"],
            "base_content_hash": saved["content_hash"],
            "client_seq": "2",
            "operation_id": uid(),
            "markdown": "B",
        }
        write(content, {**second, "writer_id": uid(), "markdown": "C", "operation_id": uid()})
        assert write(content, second, code=409)["code"] == "REVISION_CONFLICT"
        assert get(note)["markdown"] == "C"
        assert write(content, save) == saved
        with db.engine.begin() as conn:
            conn.execute(
                update(heads).values(authorization_version=heads.c.authorization_version + 2)
            )
        assert write(content, save) == saved
        reopen = {
            **req,
            "operation_id": uid(),
            "edit_token": result["edit_token"],
            "expected_revision": "2",
            "completed": False,
        }
        write(complete, reopen, code=409)
        fresh = next(r for r in get("tasks")["items"] if r["id"] == t["id"])
        reopen["edit_token"] = fresh["edit_token"]
        same = get("notes/" + b["id"])
        draft = {
            **save,
            "edit_token": same["edit_token"],
            "base_content_hash": same["content_hash"],
            "operation_id": uid(),
        }
        with db.engine.begin() as conn:
            conn.execute(update(libraries).values(epoch=uid()))
            from app.infrastructure.schema import history_epochs

            conn.execute(
                history_epochs.insert().values(
                    library_id=origin["library_id"], epoch=origin["library_epoch"]
                )
            )
        write(complete, reopen, code=403)
        current = connect()
        before = watermark()
        assert write(complete, reopen, code=409)["code"] == "LIBRARY_EPOCH_CHANGED"
        write(complete, {**reopen, **current}, code=409)
        write(complete, {**reopen, **current, "edit_token": None}, code=409)
        assert watermark() == before
        with db.engine.connect() as conn:
            assert conn.scalar(select(tasks.c.completed_at).where(tasks.c.id == t["id"])) <= now()
            assert set(
                conn.scalars(select(task_links.c.note_id).where(task_links.c.task_id == t["id"]))
            ) == set(notes)
        write("notes/" + b["id"] + "/content", {**draft, **current}, code=409)
        write("notes/" + b["id"] + "/content", {**draft, **current, "library_id": uid()}, code=409)
        with db.engine.begin() as conn:
            conn.execute(
                update(task_links)
                .where(task_links.c.task_id == t["id"], task_links.c.note_id == b["id"])
                .values(note_id=c["id"])
            )
        stale = {
            **current,
            "operation_id": uid(),
            "expected_revision": "2",
            "title": "stale",
            "edit_token": reopen["edit_token"],
            "note_ids": notes + [c["id"]],
        }
        write(path, stale, code=409)
        assert watermark() == before
        notes = [a["id"], c["id"]]
        from app.platform.files import durable_write
        from secrets import token_bytes

        fresh = next(r for r in get("tasks")["items"] if r["id"] == t["id"])
        durable_write(db.config.root / "secrets/session.key", token_bytes(32))
        current = connect()
        write(complete, {**reopen, **current, "edit_token": fresh["edit_token"]}, code=409)
        assert watermark() == before
        fresh = next(r for r in get("tasks")["items"] if r["id"] == t["id"])
        reopened = write(complete, {**reopen, **current, "edit_token": fresh["edit_token"]})
        assert reopened["revision"] == "3"
        title = {
            **current,
            "operation_id": uid(),
            "expected_revision": "3",
            "edit_token": reopened["edit_token"],
            "title": "new",
        }
        assert set(write(path, title)["note_ids"]) == set(notes)
        updated = next(r for r in get("tasks")["items"] if r["id"] == t["id"])
        assert updated["due_date"] == "2026-12-16"
        from app.supervisor.backup import backup
        from app.modules.transfer.archive import unpack

        package = unpack(backup(db, db.config.root / "backups" / (uid() + ".zip")))
        for token in (saved["edit_token"], reopened["edit_token"]):
            assert token.encode() not in package["database.json"]
            assert token.encode().hex().encode() not in package["database.sql"]


def test_permission_boundaries(db):
    from sqlalchemy import Engine, event, update
    from app.modules.notes.schema import notes
    from app.infrastructure.schema import receipts
    from app.supervisor.lan import LANListeners
    from app.worker.queue import claim, renew
    from app.core.errors import Problem
    import pytest

    def state():
        with db.engine.connect() as c:
            return (
                tuple(c.execute(select(heads)).one()),
                *[
                    c.scalar(select(func.count()).select_from(t))
                    for t in (receipts, jobs, events, notes)
                ],
            )

    listener = LANListeners(db.config.root)
    with TestClient(create_app(db.config, lan=True), base_url="http://10.0.0.5") as client:
        assert client.get("/api/v1/bootstrap").status_code == 403
        listener.write("running")
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers.update({"x-csrf-token": boot["csrf_token"], "Origin": "http://10.0.0.5"})
        req = {"library_epoch": boot["library_epoch"], "operation_id": uid(), "title": "lan"}
        path = "/api/v1/notes"
        row = client.post("/api/v1/tasks", json={**req, "operation_id": uid()}).json()["data"]
        before = state()

        # 在真实锁语句执行后、应用核验前模拟停用。
        def close(conn, cursor, statement, params, context, many):
            if "library_heads" in statement and "FOR UPDATE" in statement:
                listener.stop()

        event.listen(Engine, "after_cursor_execute", close)
        try:
            assert client.post(path, json=req).status_code == 403
        finally:
            event.remove(Engine, "after_cursor_execute", close)
        assert client.post(path, json=req).status_code == 403
        listener.write("running")
        assert client.post(path, json=req).status_code == 403
        client.headers["x-csrf-token"] = client.get("/api/v1/bootstrap").json()["data"][
            "csrf_token"
        ]
        complete = {
            **req,
            "library_id": row["library_id"],
            "edit_token": row["edit_token"],
            "expected_revision": row["revision"],
            "completed": True,
        }
        complete.pop("title")
        assert (
            client.put("/api/v1/tasks/" + row["id"] + "/completion", json=complete).status_code
            == 409
        )
        assert state() == before
        # 已在锁内获准的写入可完成。停用从下一次授权检查开始生效。
        def close_after_write(conn, cursor, statement, params, context, many):
            if statement.startswith("INSERT INTO notes "):
                listener.stop()

        event.listen(Engine, "after_cursor_execute", close_after_write)
        try:
            created = client.post(path, json=req)
        finally:
            event.remove(Engine, "after_cursor_execute", close_after_write)
        assert created.status_code == 200
        assert client.post(path, json=req).status_code == 403
        listener.write("running")
        client.headers["x-csrf-token"] = client.get("/api/v1/bootstrap").json()["data"]["csrf_token"]
        note = created.json()["data"]["id"]
        receipt = (
            "/api/v1/operations/" + req["operation_id"] + "?library_epoch=" + req["library_epoch"]
        )
        assert client.get(receipt).json()["data"]["state"] == "committed"
        before = state()
        with db.engine.begin() as c:
            c.execute(update(notes).where(notes.c.id == note).values(state="trashed"))
        assert client.get(receipt).status_code == 410
        assert client.post(path, json=req).status_code == 410
        with db.engine.begin() as c:
            c.execute(update(notes).where(notes.c.id == note).values(state="active"))
        atomic_json(db.gate.intent, {"operation": "backup"})
        try:
            assert client.post(path, json=req).status_code == 423
            for call in (lambda: claim(db), lambda: renew(db, {})):
                with pytest.raises(Problem, match="维护"):
                    call()
        finally:
            db.gate.intent.unlink()
        assert state() == before
        listener.stop()
    print("LAN lock, disabled, reopened, unreadable receipt, maintenance claim and renew OK")
