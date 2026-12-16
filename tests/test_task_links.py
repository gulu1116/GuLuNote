"""P01 task writes on an isolated, initialized test library."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.types import uid
from app.infrastructure.schema import metadata, events
from app.main import create_app


def snapshot(db):
    with db.engine.connect() as c:
        return {
            name: sorted(map(repr, c.execute(select(table))))
            for name, table in metadata.tables.items()
        }


def origin(row):
    return {
        "library_epoch": row["library_epoch"],
        "library_id": row["library_id"],
        "expected_revision": row["revision"],
        "edit_token": row["edit_token"],
    }


def test_task_links(db):
    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers["x-csrf-token"] = boot["csrf_token"]
        epoch = boot["library_epoch"]

        def send(method, path, data, status=200):
            payload = {"operation_id": uid(), "library_epoch": epoch, **data}
            resp = client.request(method, "/api/v1/" + path, json=payload)
            assert resp.status_code == status, (path, resp.status_code)
            return resp.json()["data" if status == 200 else "error"]

        def get(path):
            resp = client.get("/api/v1/" + path)
            assert resp.status_code == 200, resp.status_code
            return resp.json()["data"]

        a, b, c, d = sorted(send("POST", "notes", {"title": x})["id"] for x in "ABCD")
        fields = dict(title="task", description="", plan_kind="none", plan_start=None,
                      due_date="2026-12-16")
        task = send("POST", "tasks", {**fields, "note_ids": [c, a, b, b]})
        path = "tasks/" + task["id"]
        completion = path + "/completion"
        before = snapshot(db)
        legacy = {"expected_revision": "1"}
        # 旧首页第一笔失败即中止，独立直调另测。
        send("PUT", path, {**legacy, **fields, "note_ids": [a]}, 409)
        assert before == snapshot(db)
        send("PUT", completion, {**legacy, "completed": True}, 409)
        assert before == snapshot(db)
        send("POST", path + "/delete", legacy, 409)
        for ids in ([], [a], [a, b], [a, b, d], None):
            send("PUT", path, {**origin(task), "title": "bad", "note_ids": ids},
                 422 if ids is None else 409)
        assert before == snapshot(db)
        row = next(t for t in get("tasks")["items"] if t["id"] == task["id"])
        assert row["note_ids"] == [a, b, c] and row["completed_at"] is None
        req = {**origin(row), "completed": True, "operation_id": uid()}
        done = send("PUT", completion, req)
        assert done["revision"] == "2" and done["note_ids"] == [a, b, c]
        after = snapshot(db)
        assert send("PUT", completion, req) == done
        assert send("PUT", completion, {**req, "edit_token": done["edit_token"]}, 409)[
            "code"
        ] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        assert after == snapshot(db)
        assert send("PUT", completion, {**origin(done), "completed": True}) == done
        send("PUT", completion, {"expected_revision": "2", "completed": False}, 409)
        opened = send("PUT", completion, {**origin(done), "completed": False})
        assert opened["revision"] == "3"
        with db.engine.connect() as conn:
            facts = conn.execute(select(events).where(events.c.entity_id == task["id"])
                                 .order_by(events.c.after_revision)).mappings().all()
            assert [f["action"] for f in facts] == ["create", "complete", "reopen"]
            assert all(str(f["due_date"]) == fields["due_date"] for f in facts[1:])
        assert done["completed_at"] and opened["completed_at"] is None
        assert get(path)["edit_token"] == opened["edit_token"]
        assert send("PUT", completion, req) == done
        assert get(path)["revision"] == "3"
        edited = send("PUT", path, {**origin(opened), "description": "updated"})
        assert edited["note_ids"] == [a, b, c] and edited["title"] == "task"
        assert edited["revision"] == "4"
        before = snapshot(db)
        for method, endpoint, fields in [
            ("PATCH", path, {"fields": {"title": "bad"}}),
            ("PUT", path, {"title": "bad"}),
            ("PUT", completion, {"completed": True}),
        ]:
            for bad in [{"library_id": uid()}, {"library_epoch": uid()},
                        {"edit_token": "wrong"}, {"edit_token": None}]:
                send(method, endpoint, {**origin(edited), **fields, **bad}, 409)
        for data, status in [
            ({"fields": {"title": " "}}, 422),
            ({"fields": {"plan_kind": "week", "plan_start": "2026-12-16"}}, 422),
            ({"add_note_ids": [a], "remove_note_ids": [a]}, 422),
            ({"add_note_ids": [d, uid()], "remove_note_ids": [a]}, 404),
            ({"remove_note_ids": [d]}, 409),
        ]:
            send("PATCH", path, {**origin(edited), **data}, status)
        assert before == snapshot(db)
        changed = send("PATCH", path, {
            **origin(edited), "fields": {"title": "new", "due_date": None},
            "add_note_ids": [d, d], "remove_note_ids": [b, c],
        })
        assert changed["note_ids"] == [a, d] and changed["revision"] == "5"
        assert changed["note_task_counts"] == {a: 1, b: 0, c: 0, d: 1}
        assert changed["due_date"] is None and changed["description"] == "updated"
        noop = send("PATCH", path, {**origin(changed), "add_note_ids": [a]})
        assert noop["revision"] == "5"
        # AC-112 在只读到 A 的另一端仍保留陈旧表单。
        single = send("PATCH", path, {**origin(changed), "remove_note_ids": [d]})
        pair = send("PATCH", path, {**origin(single), "add_note_ids": [b]})
        before = snapshot(db)
        for payload in [origin(single), {"expected_revision": single["revision"]}]:
            err = send("PUT", path, {**payload, "title": "stale", "note_ids": [a]}, 409)
            assert err["code"] == "REVISION_CONFLICT"
        assert before == snapshot(db) and get(path)["note_ids"] == [a, b]
        done = send("PUT", completion, {**origin(pair), "completed": True})
        assert done["note_ids"] == [a, b] and done["revision"] == "8"
        with TestClient(create_app(db.config, management=True)) as restart:
            reread = restart.get("/api/v1/" + path).json()["data"]
            assert reread["completed_at"] == done["completed_at"] and reread["note_ids"] == [a, b]
