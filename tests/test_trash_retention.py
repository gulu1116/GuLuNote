from datetime import timedelta
from sqlalchemy import select, update
from app.core.types import uid, now
from app.infrastructure.uow import internal
from app.infrastructure.schema import settings
from app.modules.notes.schema import notes
from app.modules.catalog.schema import folders
from app.modules.notes.retention import expire
from app.worker.main import run_once
from test_notes import post


def configure(client, days, revision="0"):
    return client.put(
        "/api/v1/settings/trash_retention_days",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": revision,
            "value": days,
        },
    )


def drain(db):
    for _ in range(100):
        if not run_once(db):
            return
    raise AssertionError("cleanup did not converge")


def test_trash_expiry_requires_opt_in_and_preserves_notes_after_rejected_legacy_archive(client, db):
    old = post(client, "/notes", title="old trash").json()["data"]
    active = post(client, "/notes", title="active").json()["data"]
    archived = post(client, "/notes", title="archive").json()["data"]
    post(client, f"/notes/{old['id']}/trash", expected_revision="1")
    rejected = client.put(
        f"/api/v1/notes/{archived['id']}/archive",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "1",
            "value": True,
        },
    )
    assert rejected.status_code == 409
    with db.engine.begin() as conn:
        conn.execute(
            update(notes)
            .where(notes.c.id == old["id"])
            .values(trashed_at=now() - timedelta(days=60))
        )
    at = now().timestamp()
    assert internal(db, client.epoch, lambda tx: expire(tx, at)) == 0
    assert configure(client, 30).status_code == 200
    assert internal(db, client.epoch, lambda tx: expire(tx, at)) == 1
    drain(db)
    assert client.get("/api/v1/notes/" + old["id"]).status_code == 410
    assert client.get("/api/v1/notes/" + active["id"]).status_code == 200
    assert client.get("/api/v1/notes/" + archived["id"]).status_code == 200


def test_newer_trash_protects_parent_without_starving_other_groups(client, db):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    blocked = []
    for i in range(21):
        f = post(client, "/folders", parent_id=root, name=f"protected{i}").json()["data"]
        post(client, "/notes", folder_id=f["id"], title="newer trash")
        post(client, f"/folders/{f['id']}/trash", expected_revision="1")
        blocked.append(f["id"])
    eligible = post(client, "/folders", parent_id=root, name="old empty").json()["data"]
    post(client, f"/folders/{eligible['id']}/trash", expected_revision="1")
    with db.engine.begin() as conn:
        conn.execute(
            update(folders)
            .where(folders.c.id.in_([*blocked, eligible["id"]]))
            .values(trashed_at=now() - timedelta(days=60))
        )
    assert configure(client, 30).status_code == 200
    assert internal(db, client.epoch, lambda tx: expire(tx, now().timestamp())) == 1
    drain(db)
    with db.engine.connect() as conn:
        assert not conn.scalar(select(folders.c.id).where(folders.c.id == eligible["id"]))
        assert (
            len(
                list(
                    conn.execute(
                        select(folders.c.id).where(
                            folders.c.id.in_(blocked), folders.c.state == "trashed"
                        )
                    )
                )
            )
            == 21
        )
    future = (now() + timedelta(days=31)).timestamp()
    assert internal(db, client.epoch, lambda tx: expire(tx, future)) == 20
    assert internal(db, client.epoch, lambda tx: expire(tx, future)) == 1
    drain(db)
    assert client.get("/api/v1/trash").json()["data"]["items"] == []


def test_setting_validation_and_restore_disable_retention(client, db, tmp_path):
    from app.supervisor.backup import backup, restore
    from app.infrastructure.db import Database

    for invalid in [-1, 1, True, "30"]:
        assert configure(client, invalid).status_code == 422
    assert configure(client, 90).status_code == 200
    assert configure(client, 0).status_code == 409
    package = tmp_path / "retention.zip"
    backup(db, package)
    restore(db, package, True)
    restored = Database(db.config)
    try:
        with restored.engine.connect() as conn:
            row = (
                conn.execute(select(settings).where(settings.c.key == "trash_retention_days"))
                .mappings()
                .one()
            )
            assert row["value_json"] == 0 and row["revision"] == 2
    finally:
        restored.engine.dispose()


def test_permanent_folder_deletion_with_contents_uses_a_valid_preview(client, db):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="待删除目录").json()["data"]
    note = post(
        client, "/notes", folder_id=folder["id"], title="目录中的笔记", markdown="完整正文"
    ).json()["data"]
    post(client, f"/folders/{folder['id']}/trash", expected_revision="1")
    preview = post(client, "/trash/previews", target_type="folder", target_id=folder["id"])
    assert preview.status_code == 200
    data = preview.json()["data"]
    assert data["notes"] == 1 and data["folders"] == 1
    assert post(client, "/deletions", preview_token=data["preview_token"]).status_code == 200
    drain(db)
    assert client.get("/api/v1/notes/" + note["id"]).status_code == 410
