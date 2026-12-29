from datetime import timedelta, timezone
from sqlalchemy import select, delete, update
from app.core.types import uid, now
from app.core.errors import Problem
from app.infrastructure.uow import internal
from app.infrastructure.schema import settings, changes, events, heads
from app.modules.notes import retention, service
from app.modules.notes.schema import notes
from app.modules.tasks import service as task_service
from app.modules.tasks.schema import tasks, task_links
from app.worker.main import run_once
from test_notes import post
from test_note_lifecycle import recycle, restore_group


def test_note_availability(client, db):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    ids = [post(client, "/notes", folder_id=folder).json()["data"]["id"] for _ in range(2)]
    tid = uid()
    with db.engine.begin() as c:
        lid = db.identity(c)["id"]
        c.execute(tasks.insert().values(id=tid, library_id=lid, title="T", description="",
                                       plan_kind="none", revision=1, created_at=now(), updated_at=now()))
        c.execute(task_links.insert(), [
            dict(task_id=tid, note_id=nid, is_broken=bool(i)) for i, nid in enumerate(ids)])

    def snapshot():
        with db.engine.connect() as c:
            return [c.execute(select(t)).all() for t in (tasks, task_links, notes, events, changes, heads)]

    def verify(rev, reason):
        with db.engine.connect() as c:
            assert c.scalar(select(tasks.c.revision).where(tasks.c.id == tid)) == rev
            facts = c.execute(select(events).where(events.c.entity_id == tid)
                              .order_by(events.c.after_revision)).mappings().all()
            assert len(facts) == rev - 1
            assert len(c.execute(select(changes).where(changes.c.entity_id == tid)).all()) == rev-1
            delta = facts[-1]["delta"]["availability"]
            assert {d["note_id"] for d in delta} == set(ids)
            assert all(d["after"] == reason for d in delta)
            print("availability", rev, reason, len(delta))

    preview = post(client, "/recycle-previews", target_type="folder", target_id=folder).json()["data"]
    command = dict(preview_token=preview["preview_token"], expected_revision="1", operation_id=uid())
    before = snapshot()
    endpoint = f"/folders/{folder}/trash"
    if not hasattr(task_service, "set_note_availability"):
        assert post(client, endpoint, **command).json()["error"]["code"] == "TASK_LINKS_PENDING"
        assert snapshot() == before
        print("missing hook rejected")
        return
    assert post(client, endpoint, **command).status_code == 200
    assert post(client, endpoint, **command).headers["x-operation-replayed"] == "true"
    verify(2, "trashed")
    assert restore_group(client, "folder", folder, "2").status_code == 200
    verify(3, None)
    for index, nid in enumerate(ids):
        assert recycle(client, "note", nid, "3").status_code == 200
    with db.engine.begin() as c:
        c.execute(update(notes).where(notes.c.id.in_(ids)).values(trashed_at=now()-timedelta(days=40)))
        c.execute(settings.insert().values(library_id=lid,key="trash_retention_days",value_json=30,revision=1))

    def fail(tx, nid):
        raise Problem("INJECTED", "Rollback the entire group")

    before = snapshot()
    service.delete_hooks.append(fail)
    try:
        try:
            internal(db, client.epoch, lambda tx: retention.expire(tx, now().replace(tzinfo=timezone.utc).timestamp()))
        except Problem as exc:
            assert exc.code == "INJECTED"
        else:
            raise AssertionError("Expected rollback")
        assert snapshot() == before
    finally:
        service.delete_hooks.remove(fail)
    assert internal(db, client.epoch, lambda tx: retention.expire(
        tx, now().replace(tzinfo=timezone.utc).timestamp())) == 2
    verify(6, "deleted")
    with db.engine.begin() as c:
        c.execute(delete(task_links).where(task_links.c.note_id == ids[0]))
    for _ in ids:
        assert run_once(db)
    verify(6, "deleted")
    with db.engine.connect() as c:
        assert c.scalars(select(task_links.c.note_id).where(task_links.c.task_id == tid)).all()==ids[1:]
        assert not c.scalar(select(notes.c.id).where(notes.c.id.in_(ids)))


def test_permanent_confirmation_marker(client, db):
    from app.infrastructure.schema import tombstones

    nid = post(client, "/notes").json()["data"]["id"]
    tid = uid()
    with db.engine.begin() as c:
        lid = db.identity(c)["id"]
        c.execute(tasks.insert().values(id=tid, library_id=lid, title="T", description="",
                                       plan_kind="none", revision=1, created_at=now(), updated_at=now()))
        c.execute(task_links.insert().values(task_id=tid, note_id=nid, is_broken=True))

    def verify(revision, confirmed, cleaned):
        with db.engine.connect() as c:
            assert c.scalar(select(tasks.c.revision).where(tasks.c.id == tid)) == revision
            markers = c.scalars(select(changes.c.seq).where(
                changes.c.library_id == lid, changes.c.entity_type == "note",
                changes.c.entity_id == nid, changes.c.action == "delete",
                changes.c.revision == 0)).all()
            assert len(markers) == int(confirmed)
            assert bool(c.scalar(select(tombstones.c.entity_id).where(
                tombstones.c.entity_type == "note", tombstones.c.entity_id == nid))) == cleaned
            assert len(c.scalars(select(events.c.id).where(events.c.entity_id == tid)).all()) == revision-1
            print("confirmation", revision, len(markers), cleaned)

    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    command = dict(preview_token=preview["preview_token"], operation_id=uid())
    verify(1, False, False)
    result = post(client, "/deletions", **command)
    if not hasattr(task_service, "set_note_availability"):
        assert result.json()["error"]["code"] == "TASK_LINKS_PENDING"
        verify(1, False, False)
        return
    assert result.status_code == 200, result.text
    verify(2, True, False)
    assert post(client, "/deletions", **command).headers["x-operation-replayed"] == "true"
    verify(2, True, False)
    assert run_once(db)
    verify(2, True, True)
    assert post(client, "/deletions", **command).headers["x-operation-replayed"] == "true"
    verify(2, True, True)


def test_disjoint_jobs(client, db):
    from app.infrastructure.schema import jobs
    from app.modules.catalog.schema import folders

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    for parent_first in (False, True):
        folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
        child, other = [post(client, "/notes", folder_id=folder).json()["data"]["id"] for _ in range(2)]

        def preview(kind, target):
            return post(client, "/deletion-previews", target_type=kind, target_id=target)

        def confirm(token):
            return dict(operation_id=uid(), preview_token=token.json()["data"]["preview_token"])

        parent_cmd = confirm(preview("folder", folder))
        child_cmd = confirm(preview("note", child))
        first, second = (parent_cmd, child_cmd) if parent_first else (child_cmd, parent_cmd)
        assert post(client, "/deletions", **first).status_code == 200
        assert post(client, "/deletions", **first).headers["x-operation-replayed"] == "true"
        with db.engine.connect() as c:
            before = [c.execute(select(t)).all() for t in (notes, folders, jobs, heads, changes)]
        refused = post(client, "/deletions", **second)
        assert refused.status_code == (410 if parent_first else 409), refused.text
        if not parent_first:
            assert preview("folder", folder).json()["error"]["code"] == "DELETE_IN_PROGRESS"
            assert client.get("/api/v1/notes/"+other).status_code == 200
        with db.engine.connect() as c:
            assert before == [c.execute(select(t)).all() for t in (notes, folders, jobs, heads, changes)]
        assert run_once(db)
        assert post(client, "/deletions", **first).headers["x-operation-replayed"] == "true"
        if not parent_first:
            assert post(client, "/deletions", **second).status_code == 409
            fresh = confirm(preview("folder", folder))
            assert post(client, "/deletions", **fresh).status_code == 200
            assert run_once(db)
        with db.engine.connect() as c:
            assert not c.scalar(select(folders.c.id).where(folders.c.id == folder))
            assert not c.scalar(select(notes.c.id).where(notes.c.id.in_([child, other])))
            assert not c.scalar(select(jobs.c.id).where(jobs.c.state == "retry_wait"))
        print("disjoint jobs", parent_first, refused.status_code)


def test_recycle_scope(client, db):
    from app.modules.notes.schema import previews

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    child, other = [post(client, "/notes", folder_id=folder).json()["data"]["id"] for _ in range(2)]
    linked = hasattr(task_service, "set_note_availability")
    if linked:
        tid = uid()
        with db.engine.begin() as c:
            c.execute(tasks.insert().values(id=tid, library_id=db.identity(c)["id"], title="T",
                      description="", plan_kind="none", revision=1, created_at=now(), updated_at=now()))
            c.execute(task_links.insert(), [dict(task_id=tid, note_id=n, is_broken=False)
                                            for n in (child, other)])
    for kind, target in (("note", child), ("folder", folder)):
        endpoint = f"/{kind}s/{target}/trash"
        assert post(client, endpoint, expected_revision="1").status_code == 422

        def preview():
            return post(client, "/recycle-previews", target_type=kind, target_id=target).json()["data"]

        old = preview()["preview_token"]
        with db.engine.begin() as c:
            c.execute(update(previews).where(previews.c.id == old).values(expires_at=now()-timedelta(days=1)))
        rejected = post(client, endpoint, expected_revision="1", preview_token=old)
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "PREVIEW_CHANGED"
        current = preview()
        assert current["notes"] == 1 and current["tasks"] == int(linked)
        if kind == "folder":
            assert current["previously_trashed"] == 1
        result = post(client, endpoint, expected_revision="1", preview_token=current["preview_token"])
        assert result.status_code == 200 and result.json()["data"]["notes"] == 1
        print("recycle scope", kind, current["notes"], current["tasks"], "422 409 200")
    with db.engine.connect() as c:
        assert dict(c.execute(select(notes.c.id, notes.c.trash_group_id).where(
            notes.c.id.in_([child, other]))).all()) == {child: child, other: folder}
        if linked:
            assert c.scalar(select(tasks.c.revision).where(tasks.c.id == tid)) == 3
            latest = c.scalar(select(events.c.delta).where(
                events.c.entity_id == tid, events.c.after_revision == 3))
            assert [d["note_id"] for d in latest["availability"]] == [other]


def test_cleanup_rechecks_all_members_before_publishing_tombstones(client, sql_calls):
    import pytest
    from app.infrastructure.schema import tombstones
    from app.worker.queue import claim

    db = client.app.state.db
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="pending").json()["data"]["id"]
    ids = [post(client, "/notes", folder_id=folder, markdown=uid()).json()["data"]["id"] for _ in range(4)]
    live = post(client, "/notes", markdown="active").json()["data"]["id"]
    token = post(client, "/deletion-previews", target_type="folder", target_id=folder).json()["data"]
    assert post(client, "/deletions", preview_token=token["preview_token"]).is_success
    job = claim(db)
    assert job["type"] == "delete"
    with db.engine.connect() as conn:
        before = conn.execute(select(notes).order_by(notes.c.id)).all()
    for stale in (ids[0], live, uid()):
        with pytest.raises(Problem) as raised:
            service.cleanup(db, {**job, "payload_json": {"notes": [*ids, stale], "folders": [folder]}})
        assert raised.value.code == "NOTE_CHANGED"
        with db.engine.connect() as conn:
            assert conn.execute(select(notes).order_by(notes.c.id)).all() == before
            assert not conn.scalar(select(tombstones.c.entity_id))
    sql_calls.clear()
    service.cleanup(db, job)
    assert sum(s.startswith("DELETE FROM notes ") for s in sql_calls) == 1
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(tombstones.c.entity_id))) == set(ids)
        assert conn.execute(select(notes.c.id, notes.c.markdown)).all() == [(live, "active")]
