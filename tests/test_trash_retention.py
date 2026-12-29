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
from test_note_lifecycle import recycle


def configure(client, days, revision="0"):
    from test_workspace import bootstrap

    boot = bootstrap(client)
    body = dict(
        operation_id=uid(), library_epoch=client.epoch, library_id=boot["library_id"],
        authorization_version=boot["authorization_version"],
        expected_revision=boot["capabilities"]["feature_state"]["revision"],
        changes=[dict(key="trash_retention_days", expected_revision=revision, value=days)],
    )
    result = client.post("/api/v1/settings/preview", json=body)
    if result.status_code != 200:
        return result
    data = result.json()["data"]
    return client.post("/api/v1/settings/batch", json={
        **body, **{k: data[k] for k in ("expires", "confirmed", "edit_token")}
    })


def legacy_configure(client, days, revision="0"):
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
    assert recycle(client, "note", old["id"], "1").status_code == 200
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
    assert legacy_configure(client, 30).status_code == 409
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
        assert recycle(client, "folder", f["id"], "1").status_code == 200
        blocked.append(f["id"])
    eligible = post(client, "/folders", parent_id=root, name="old empty").json()["data"]
    assert recycle(client, "folder", eligible["id"], "1").status_code == 200
    with db.engine.begin() as conn:
        conn.execute(
            update(folders)
            .where(folders.c.id.in_([*blocked, eligible["id"]]))
            .values(trashed_at=now() - timedelta(days=60))
        )
    assert legacy_configure(client, 30).status_code == 409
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


def test_setting_validation_and_restore_disable_retention(restore_copy, client, db, tmp_path):
    from app.supervisor.backup import backup
    from app.infrastructure.db import Database

    for invalid in [-1, 1, True, "30"]:
        assert configure(client, invalid).status_code == 422
    assert configure(client, 90).status_code == 200
    assert configure(client, 0).status_code == 409
    package = tmp_path / "retention.zip"
    backup(db, package)
    restore_copy(package)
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
    assert recycle(client, "folder", folder["id"], "1").status_code == 200
    preview = post(client, "/trash/previews", target_type="folder", target_id=folder["id"])
    assert preview.status_code == 200
    data = preview.json()["data"]
    assert data["notes"] == 1 and data["folders"] == 1
    assert post(client, "/deletions", preview_token=data["preview_token"]).status_code == 200
    drain(db)
    assert client.get("/api/v1/notes/" + note["id"]).status_code == 410


def test_existing_retention_uses_newest_member_and_does_not_starve_others(client, db):
    """Exercise a previously configured policy independently of the settings endpoint."""
    from datetime import timezone

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    protected = []
    for index in range(21):
        fid = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
        post(client, "/notes", folder_id=fid, title=str(index))
        assert recycle(client, "folder", fid, "1").status_code == 200
        protected.append(fid)
    ready = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    assert recycle(client, "folder", ready, "1").status_code == 200
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id.in_([*protected, ready]))
                     .values(trashed_at=now()-timedelta(days=60)))
        conn.execute(settings.insert().values(library_id=db.identity(conn)["id"],
                     key="trash_retention_days", value_json=30, revision=1))
    stamp = now().replace(tzinfo=timezone.utc).timestamp()
    assert internal(db, client.epoch, lambda tx: expire(tx, stamp)) == 1
    drain(db)
    with db.engine.connect() as conn:
        assert not conn.scalar(select(folders.c.id).where(folders.c.id == ready))
        assert len(conn.scalars(select(folders.c.id).where(folders.c.id.in_(protected))).all()) == 21
    for expected in (20, 1):
        assert internal(db, client.epoch, lambda tx: expire(tx, stamp+31*86400)) == expected
    drain(db)
    assert not client.get("/api/v1/trash").json()["data"]["items"]


def test_worker_expiry_cleans_only_writing_data_of_permanently_deleted_notes(client, db):
    import subprocess
    import sys
    from pathlib import Path

    import app
    from app.modules.writing.schema import drafts, goals
    from test_writing import original

    old, recent, active = [post(client, "/notes", title=t).json()["data"]["id"]
                           for t in ("old", "recent", "active")]
    for nid in (old, recent, active):
        proof = original(client, nid)
        path = "/writing/" + nid
        assert post(client, path, **proof, action="add", body="keep-" + nid).is_success
        assert post(client, path, **proof, action="goal", target=2000).is_success
    for nid in (old, recent):
        assert recycle(client, "note", nid, "1").is_success
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == old).values(trashed_at=now() - timedelta(days=60)))
    assert configure(client, 30).is_success

    # The API has already registered its handlers in the test process. Start a worker without it.
    subprocess.run([sys.executable, "-c", """
from app.core.config import Config
from app.infrastructure.db import Database
from app.worker.main import load_handlers, run_once

db = Database(Config.load())
assert db.config.mode == "test" and "test" in db.config.root.parts
assert db.engine.url.database.startswith("gulunote_test")
db.verify()
load_handlers()
from app.worker.maintenance import collect
collect(db)
for _ in range(10):
    if not run_once(db):
        break
db.engine.dispose()
"""], cwd=Path(app.__file__).resolve().parents[1], check=True, timeout=60)

    with db.engine.connect() as conn:
        assert dict(conn.execute(select(notes.c.id, notes.c.state)).all()) == {active: "active", recent: "trashed"}
        assert dict(conn.execute(select(drafts.c.note_id, drafts.c.body)).all()) == {
            nid: "keep-" + nid for nid in (active, recent)}
        assert set(conn.scalars(select(goals.c.note_id))) == {active, recent}


def test_permanent_folder_deletion_keeps_unrelated_sources_and_personal_text(client, db, sql_calls):
    from app.modules.ai.schema import batches, knowledge_cards as cards
    from app.infrastructure.schema import tombstones

    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name="folder").json()["data"]["id"]
    a, b = [post(client, "/notes", folder_id=folder, title=t).json()["data"]["id"] for t in "ab"]
    other = post(client, "/notes", title="independent").json()["data"]["id"]

    def source(nid):
        return dict(note_id=nid, title=nid, path=["folder"], excerpt="quote")

    shared, independent = [source(a), source(b)], [source(other)]
    history = [{"sources": shared}, {"sources": independent}]
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        scope = dict(library_id=lib["id"], epoch=lib["epoch"], created_at=now())
        for slot, sources in (("active", shared + independent), ("historic", independent)):
            conn.execute(cards.insert().values(
                **scope, id=uid(), request_id=uid(), kind="study", title="review", slot=slot,
                note_id=None, sources_json=sources, body="generated", scope_json={},
                payload_json={"user_notes": "personal", "history": history}, revision=1,
                updated_at=now()))
        conn.execute(batches.insert().values(
            **scope, id=uid(), provider_id=uid(), items_json=[*shared, *independent]))

    assert recycle(client, "folder", folder, "1").is_success
    token = post(client, "/trash/previews", target_type="folder", target_id=folder).json()["data"]
    sql_calls.clear()
    assert post(client, "/deletions", preview_token=token["preview_token"]).is_success
    scans = [s for s in sql_calls if s.startswith("SELECT")]
    drain(db)
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(tombstones.c.entity_id))) == {a, b}
        assert list(conn.scalars(select(notes.c.id))) == [other]
        items = conn.scalar(select(batches.c.items_json))
        assert items == [{**s, "title": "已删除笔记"} for s in shared] + independent
        active, historic = conn.execute(select(cards).order_by(cards.c.slot)).mappings()
        assert active["body"] == "" and active["title"] == "来源不可用的回顾卡"
        assert active["sources_json"] == [
            {**s, "excerpt": "", "title": "来源已删除", "path": []} for s in shared
        ] + independent
        assert active["payload_json"] == dict(user_notes="personal", source_deleted=True, history=history[1:])
        assert active["revision"] == 3
        assert historic["body"] == "generated" and historic["sources_json"] == independent
        assert historic["payload_json"] == dict(user_notes="personal", history=history[1:])
        assert historic["revision"] == 2
    for table in ("knowledge_cards", "ai_organization_batches"):
        assert sum(f"FROM {table}" in s for s in scans) == 1
