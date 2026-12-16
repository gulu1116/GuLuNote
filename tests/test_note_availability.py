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
from test_note_lifecycle import recycle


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
    assert post(client, f"/trash/folder/{folder}/restore", expected_revision="2").status_code == 200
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
