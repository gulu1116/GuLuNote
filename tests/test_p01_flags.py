"""单篇标志必须来自原读取，旧回执只能返回当时的结果。"""

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.types import uid, digest
from app.infrastructure.schema import metadata, heads, receipts, events, jobs, libraries, changes
from app.main import create_app
from app.modules.catalog.schema import sections, note_tags
from app.modules.notes.schema import notes


def test_flags(db):
    with TestClient(create_app(db.config, management=True)) as client:

        def connect():
            boot = client.get("/api/v1/bootstrap").json()["data"]
            client.headers["x-csrf-token"] = boot["csrf_token"]
            return {key: boot[key] for key in ["library_id", "library_epoch"]}

        origin = connect()
        with db.engine.connect() as conn:
            folder = conn.scalar(select(sections.c.root_folder_id).where(sections.c.code == "work"))
        note = client.post(
            "/api/v1/notes",
            json={
                **origin,
                "operation_id": uid(),
                "folder_id": folder,
                "title": "same",
                "markdown": "original",
            },
        ).json()["data"]
        nid = note["id"]
        url = "/api/v1/notes/" + nid
        paths = {"/pin": "is_pinned", "/favorite": "is_favorite"}

        def read():
            return client.get(url).json()["data"]

        def state():
            with db.engine.connect() as conn:
                return (
                    tuple(conn.execute(select(notes).where(notes.c.id == nid)).one()),
                    list(conn.execute(select(note_tags).where(note_tags.c.note_id == nid))),
                    tuple(conn.execute(select(heads)).one()),
                    *[
                        conn.scalar(select(func.count()).select_from(t))
                        for t in (changes, receipts, events, jobs)
                    ],
                )

        def reject(path, payload, code):
            before = state()
            response = client.put(url + path, json=payload)
            error = response.json().get("error", {}).get("code")
            assert error == code, (path, response.status_code, error)
            assert state() == before
            print(
                path,
                response.json()["meta"]["request_id"],
                response.status_code,
                error,
                "unchanged",
            )

        for changed_library in (False, True):
            stale = read()
            with db.engine.begin() as conn:
                conn.execute(update(libraries).values(epoch=uid()))
                if changed_library:
                    other = uid()
                    conn.execute(update(libraries).values(id=other))
                    for table in metadata.tables.values():
                        if "library_id" in table.c:
                            conn.execute(update(table).values(library_id=other))
            current = connect()
            assert current["library_epoch"] != origin["library_epoch"]
            assert (current["library_id"] != origin["library_id"]) == changed_library
            assert (
                stale["state_hash"] == read()["state_hash"]
                and stale["revision"] == read()["revision"]
            )
            for path in paths:
                for value in (True, False):
                    legacy = dict(
                        library_epoch=current["library_epoch"],
                        operation_id=uid(),
                        expected_revision=stale["revision"],
                        value=value,
                    )
                    reject(path, legacy, "EDIT_TOKEN_INVALID")
                    command = dict(legacy, **current, edit_token=stale["edit_token"])
                    reject(path, command, "EDIT_TOKEN_INVALID")
                    reject(path, {**command, **origin}, "LIBRARY_EPOCH_CHANGED")
            origin = current

        for path, field in paths.items():
            other = next(k for k in paths if k != path)
            legacy = dict(
                library_epoch=origin["library_epoch"],
                operation_id=uid(),
                expected_revision=read()["revision"],
                value=False,
            )
            old_result = {"id": nid, "revision": legacy["expected_revision"]}
            with db.engine.begin() as c:
                c.execute(
                    receipts.insert().values(
                        library_id=origin["library_id"],
                        epoch=origin["library_epoch"],
                        operation_id=legacy["operation_id"],
                        http_status=200,
                        response_json=old_result,
                        request_hash=digest(
                            {"route": "PUT /notes/" + nid + path, "payload": legacy}
                        ),
                    )
                )
            before = state()
            old = client.put(url + path, json=legacy)
            assert (
                old.headers["X-Operation-Replayed"] == "true" and old.json()["data"] == old_result
            )
            assert state() == before
            for value in (True, False):
                row = read()
                command = dict(
                    origin,
                    operation_id=uid(),
                    value=value,
                    edit_token=row["edit_token"],
                    expected_revision=row["revision"],
                )
                reject(path, {**command, "value": int(value)}, "INVALID_INPUT")
                before = state()
                response = client.put(url + path, json=command)
                assert (
                    response.status_code == 200
                    and response.headers["X-Operation-Replayed"] == "false"
                )
                result = response.json()["data"]
                after = state()
                updated = read()
                assert updated[field] == result[field] == value
                assert result["edit_token"] == updated["edit_token"]
                assert int(result["revision"]) == int(row["revision"]) + 1
                for key in ("title", "markdown", "tags", "folder_id", "content_hash", paths[other]):
                    assert updated[key] == row[key]
                assert before[1] == after[1] and after[2][2] == before[2][2] + 1
                assert tuple(b - a for a, b in zip(before[3:], after[3:])) == (1, 1, 1, 0)
                retry = client.put(url + path, json=command)
                assert (
                    retry.headers["X-Operation-Replayed"] == "true"
                    and retry.json()["data"] == result
                )
                assert state() == after
                reject(other, command, "IDEMPOTENCY_PAYLOAD_MISMATCH")
                reject(path, {**command, "value": not value}, "IDEMPOTENCY_PAYLOAD_MISMATCH")
                reject(
                    path,
                    {**command, "edit_token": result["edit_token"]},
                    "IDEMPOTENCY_PAYLOAD_MISMATCH",
                )
                with TestClient(create_app(db.config, management=True)) as restart:
                    assert restart.get(url).json()["data"] == updated
                with db.engine.begin() as conn:
                    conn.execute(update(notes).where(notes.c.id == nid).values(state="trashed"))
                for request in (command, legacy):
                    reject(path, request, "NOTE_DELETED")
                query = (
                    "/api/v1/operations/"
                    + command["operation_id"]
                    + "?library_epoch="
                    + origin["library_epoch"]
                )
                assert client.get(query).status_code == 410
                old_query = query.replace(command["operation_id"], legacy["operation_id"])
                assert client.get(old_query).json()["data"] == {"state": "unknown"}
                with db.engine.begin() as conn:
                    conn.execute(update(notes).where(notes.c.id == nid).values(state="active"))
                print(
                    path,
                    response.json()["meta"]["request_id"],
                    "target",
                    value,
                    "replay and restart OK",
                )
            with db.engine.begin() as conn:
                conn.execute(update(libraries).values(epoch=uid()))
            origin = connect()
            reject(path, legacy, "LIBRARY_EPOCH_CHANGED")
            reject(path, command, "LIBRARY_EPOCH_CHANGED")
