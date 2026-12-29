"""Recovery authorizes the first write, including when an older client reconnects."""
from unittest.mock import patch

from sqlalchemy import select, update

from app.core.types import now, uid
from app.infrastructure import uow
from app.operations import transact
from app.infrastructure.schema import heads, metadata, receipts
from app.modules.notes import lifecycle
from app.modules.notes.routes import RecoverGroup
from app.modules.tasks import service as task_service
from app.modules.tasks.schema import task_links, tasks
from test_note_lifecycle import read_restore, recycle
from test_notes import post


def commit_old_restore(db, kind, group, command):
    # Execute the pre-version action through its real transaction. No fabricated receipt.
    route = f"POST /trash/{kind}/{group}/restore"
    cmd = RecoverGroup(**command)
    return transact(db, cmd, route, lambda tx: lifecycle.restore(tx, group, kind, cmd)).data


def snapshot(db):
    with db.engine.connect() as conn:
        return {name: conn.execute(select(table).order_by(*table.primary_key)).all()
                for name, table in metadata.tables.items()}


def exercise_restore(client, db, kind):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    ids = [post(client, "/notes", folder_id=folder).json()["data"]["id"] for _ in range(2)]
    group = folder if kind == "folder" else ids[0]
    url = f"/api/v1/trash/{kind}/{group}/restore"
    linked = hasattr(task_service, "set_note_availability")
    if linked:
        with db.engine.begin() as conn:
            lid = db.identity(conn)["id"]
            tid = uid()
            conn.execute(tasks.insert().values(id=tid, library_id=lid, title="T", description="",
                         plan_kind="none", revision=1, created_at=now(), updated_at=now()))
            conn.execute(task_links.insert(), [
                dict(task_id=tid, note_id=nid, is_broken=False) for nid in ids])

    def state(label, revision, trashed):
        data = snapshot(db)
        members = sorted((row for row in data["notes"] if row.id in ids), key=lambda r: ids.index(r.id))
        affected = [row for row in members if kind == "folder" or row.id == group]
        if kind == "folder":
            affected.append(next(row for row in data["folders"] if row.id == folder))
        assert len(affected) == (3 if kind == "folder" else 1)
        for row in affected:
            assert row.revision == revision
            assert row.state == ("trashed" if trashed else "active")
            assert row.trash_group_id == (group if trashed else None)
        if linked:
            edges = {r.note_id: r.is_broken for r in data["task_note_links"] if r.task_id == tid}
            assert edges == {ids[0]: trashed, ids[1]: trashed and kind == "folder"}
            assert next(r.revision for r in data["tasks"] if r.id == tid) == revision
        head, = data["library_heads"]
        print(kind, label, revision, [r.state for r in members], [edges[i] for i in ids] if linked else [],
              "authorization", head.authorization_version,
              "receipts/events/jobs", len(data["operation_receipts"]), len(data["business_events"]),
              len(data["jobs"]), "sync/write", head.last_change_seq, head.write_seq)
        return data

    def replay(command, visible):
        before = snapshot(db)
        receipt = "/api/v1/operations/" + command["operation_id"]
        query = client.get(receipt, params={"library_epoch": client.epoch})
        result = client.post(url, json=command)
        if visible:
            assert result.status_code == query.status_code == 200
            assert result.headers["X-Operation-Replayed"] == "true"
            assert result.json()["data"] == query.json()["data"]["result"] == {"id": group, "restored": True}
            for change in ({"authorization_version": None}, {"target_folder_id": None},
                           {"authorization_version": str(int(command.get("authorization_version", "0")) + 1)}):
                conflict = client.post(url, json={**command, **change})
                assert conflict.status_code == 409
                assert conflict.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
            other = client.post(url.replace(group, uid()), json=command)
            assert other.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        else:
            for response in (result, query):
                assert response.status_code == 410
                assert "data" not in response.json() and group not in response.text
        assert snapshot(db) == before
        print(kind, "replay POST/GET", result.status_code, query.status_code, "unchanged", len(before))

    assert recycle(client, kind, group, "1").status_code == 200
    state("old-selected", 2, True)
    old = dict(read_restore(client, kind, group, "2"), operation_id=uid())
    del old["authorization_version"]
    assert commit_old_restore(db, kind, group, old) == {"id": group, "restored": True}
    state("old-committed", 3, False)
    replay(old, True)
    assert recycle(client, kind, group, "3").status_code == 200
    replay(old, False)

    selected = read_restore(client, kind, group, "4")
    before = state("selected", 4, True)
    for field in ("library_epoch", "library_id"):
        wrong = client.post(url, json={**selected, field: uid(), "operation_id": uid()})
        assert wrong.json()["error"]["code"] == "LIBRARY_EPOCH_CHANGED"
        assert snapshot(db) == before
    for extra in ({}, {"authorization_version": None}):
        rejected = client.post(url, json={**old, "expected_revision": "4", "operation_id": uid(), **extra})
        assert rejected.status_code == 403 and rejected.json()["error"]["code"] == "AUTHORIZATION_CHANGED"
        assert snapshot(db) == before
        print(kind, "null" if extra else "missing", rejected.status_code, "unchanged", len(before))

    locked = uow.locked_tx

    def change_authorization():
        with db.engine.begin() as other:
            other.execute(update(heads).where(heads.c.library_id == selected["library_id"])
                          .values(authorization_version=heads.c.authorization_version + 1))

    def change_before_lock(database, conn):
        change_authorization()
        return locked(database, conn)

    with patch.object(uow, "locked_tx", change_before_lock):
        stale = client.post(url, json=dict(selected, operation_id=uid()))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "AUTHORIZATION_CHANGED"
    after = state("stale-denied", 4, True)
    head, = before.pop("library_heads")
    changed, = after.pop("library_heads")
    assert changed._asdict() == dict(head._mapping, authorization_version=head.authorization_version + 1)
    assert after == before

    current = dict(read_restore(client, kind, group, "4"), operation_id=uid())
    assert current["authorization_version"] != selected["authorization_version"]
    result = client.post(url, json=current)
    assert result.status_code == 200 and result.headers["X-Operation-Replayed"] == "false"
    state("committed", 5, False)
    change_authorization()
    replay(current, True)
    replay(old, True)
    assert recycle(client, kind, group, "5").status_code == 200
    replay(current, False)
    state("hidden", 6, True)


def test_note_restore_authorization(client, db):
    exercise_restore(client, db, "note")


def test_folder_restore_authorization(client, db):
    exercise_restore(client, db, "folder")


def test_restore_without_recorded_route(client, db):
    # An older digest includes both optional destination fields. Hide only the
    # route column to reproduce the legacy format, keeping the committed hash.
    group = post(client, "/notes").json()["data"]["id"]
    assert recycle(client, "note", group, "1").status_code == 200
    command = dict(operation_id=uid(), library_epoch=client.epoch, expected_revision="2",
                   target_folder_id=None, new_name=None)
    commit_old_restore(db, "note", group, command)
    with db.engine.begin() as conn:
        conn.execute(update(receipts).where(receipts.c.operation_id == command["operation_id"])
                     .values(route=None))
    url = f"/api/v1/trash/note/{group}/restore"
    before = snapshot(db)
    query = client.get("/api/v1/operations/" + command["operation_id"], params={"library_epoch": client.epoch})
    assert query.json()["data"] == {"state": "unknown"}
    assert client.post(url, json=command).headers["X-Operation-Replayed"] == "true"
    del command["new_name"]
    assert client.post(url, json=command).json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    assert snapshot(db) == before
    assert recycle(client, "note", group, "3").status_code == 200
    before = snapshot(db)
    assert client.post(url, json=dict(command, new_name=None)).status_code == 410
    assert snapshot(db) == before
