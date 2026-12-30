import base64
import json
import os
import pytest
from sqlalchemy import select, update
from app.core.errors import Problem
from app.core.types import uid, now
from app.infrastructure.db import Database
from app.infrastructure.schema import jobs
from app.infrastructure.runtime_gate import atomic_json
from app.modules.assets.schema import assets, refs
from app.modules.transfer.archive import pack, verify
from app.modules.transfer import service as transfer
from app.modules.transfer.importer import recover_imports
from app.supervisor import backup as maintenance, cutover
from app.worker.main import run_once
from app.worker.queue import claim
from api_client import post
from asset_commands import portable, upload


@pytest.mark.parametrize(
    "manifest",
    [
        [],
        None,
        {},
        {"files": [{}]},
        {"format": "gulunote-export", "format_version": 1, "complete": True, "files": [None]},
    ],
)
def test_invalid_manifest_has_structured_error(manifest):
    with pytest.raises(Problem) as error:
        verify({"manifest.json": json.dumps(manifest).encode()}, "gulunote-export")
    assert error.value.code == "INVALID_ARCHIVE"


def test_invalid_zip_and_missing_target_rejected(client, tmp_path):
    assert (
        post(
            client, "/imports/prepare", archive_base64=base64.b64encode(b"not a zip").decode()
        ).status_code
        == 422
    )
    blob = portable(tmp_path, [{"path": "a.md", "title": "A"}], {"a.md": b"A"})
    assert (
        post(client, "/imports/prepare", archive_base64=blob, target_folder_id=uid()).status_code
        == 404
    )


def test_skipped_import_links_resolve_to_existing_note(client, tmp_path):
    existing = post(client, "/notes", title="A", markdown="保留").json()["data"]["id"]
    blob = portable(
        tmp_path,
        [{"path": "a.md", "title": "A"}, {"path": "b.md", "title": "B"}],
        {"a.md": b"ignored", "b.md": b"[A](a.md)"},
    )
    p = post(client, "/imports/prepare", archive_base64=blob).json()["data"]
    r = post(
        client,
        f"/imports/{p['transfer_id']}/commit",
        preview_token=p["preview_token"],
        conflict_policy="skip",
    ).json()["data"]
    assert r["skipped"] == ["a.md"] and len(r["imported"]) == 1
    assert (
        client.get("/api/v1/notes/" + r["imported"][0]).json()["data"]["markdown"]
        == f"[A](note:{existing})"
    )


def test_markdown_import_conflict_policy_applies_to_default_inbox(client):
    post(client, "/notes", title="重复", markdown="保留")
    assert post(
        client, "/imports/markdown", title="重复", markdown="跳过", conflict_policy="skip"
    ).json()["data"]["skipped"]
    result = post(client, "/imports/markdown", title="重复", markdown="新稿").json()["data"]
    assert client.get("/api/v1/notes/" + result["id"]).json()["data"]["title"] == "重复（导入）"


def test_export_pins_survive_note_deletion_and_release_on_cancel(client, db):
    nid = post(client, "/notes").json()["data"]["id"]
    aid = upload(client, nid)
    export = post(client, "/exports", kind="note_markdown", target_ids=[nid]).json()["data"]
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    denied = post(client, "/deletions", preview_token=preview["preview_token"])
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "ASSET_IN_USE"
    with db.engine.connect() as c:
        a = c.execute(select(assets).where(assets.c.id == aid)).mappings().one()
        assert c.scalar(
            select(refs.c.asset_id).where(refs.c.asset_id == aid, refs.c.ref_kind == "export")
        )
        assert (db.asset_root / a["storage_key"]).read_bytes() == b"data"
    assert post(client, "/jobs/" + export["job_id"] + "/cancel").status_code == 200
    for _ in range(8):
        if not run_once(db):
            break
    assert (db.asset_root / a["storage_key"]).read_bytes() == b"data"
    with db.engine.connect() as c:
        assert not c.scalar(
            select(refs.c.asset_id).where(refs.c.asset_id == aid, refs.c.ref_kind == "export")
        )
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    for _ in range(8):
        if not run_once(db):
            break
    assert not (db.asset_root / a["storage_key"]).exists()


def test_export_retry_keeps_pins_until_the_final_attempt(client, db):
    from app.modules.transfer.schema import transfers
    from app.worker.queue import fail

    nid = post(client, "/notes").json()["data"]["id"]
    aid = upload(client, nid)
    export = post(client, "/exports", kind="note_markdown", target_ids=[nid]).json()["data"]
    tid = export["transfer_id"]
    job = claim(db)
    assert job["id"] == export["job_id"]
    for attempt in range(1, job["max_attempts"] + 1):
        assert job["attempt"] == attempt
        fail(db, job, "EXPORT_FAILED")
        done = attempt == job["max_attempts"]
        with db.engine.begin() as conn:
            assert conn.scalar(select(transfers.c.state).where(transfers.c.id == tid)) == (
                "failed" if done else "pending"
            )
            pin = conn.scalar(select(refs.c.asset_id).where(
                refs.c.ref_kind == "export", refs.c.asset_id == aid, refs.c.ref_owner_id == tid))
            assert pin == (None if done else aid)
            conn.execute(update(jobs).where(jobs.c.id == job["id"]).values(run_after=now()))
        if not done:
            job = claim(db)
    assert post(client, "/jobs/" + job["id"] + "/cancel").json()["data"]["state"] == "failed"


def test_stale_export_worker_cannot_delete_successful_output(client, db):
    nid = post(client, "/notes", markdown="稳定正文").json()["data"]["id"]
    result = post(client, "/exports", kind="note_markdown", target_ids=[nid]).json()["data"]
    old = claim(db)
    with db.engine.begin() as c:
        c.execute(update(jobs).where(jobs.c.id == old["id"]).values(lease_until=now()))
    current = claim(db)
    transfer.export(db, current)
    path = db.config.root / "exports" / (result["transfer_id"] + ".zip")
    content = path.read_bytes()
    with pytest.raises(Problem):
        transfer.export(db, old)
    assert path.read_bytes() == content


@pytest.mark.parametrize("phase", ["switching", "switched", "verified"])
def test_restore_interruption_recovers_valid_generation(restore_copy, client, db, tmp_path, monkeypatch, phase):
    nid = post(client, "/notes", title="恢复前", markdown="备份正文").json()["data"]["id"]
    target = tmp_path / "backup.zip"
    maintenance.backup(db, target)
    original = client.get(f"/api/v1/notes/{nid}").json()["data"]
    assert (
        client.put(
            f"/api/v1/notes/{nid}/content",
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "writer_id": uid(),
                "client_seq": "1",
                "base_revision": "1",
                "save_kind": "auto",
                "title": "恢复前",
                "markdown": "当前正文",
                "library_id": original["library_id"],
                "base_content_hash": original["content_hash"],
                "edit_token": original["edit_token"],
            },
        ).status_code
        == 200
    )

    def interrupt(path, value):
        atomic_json(path, value)
        if (phase == "switched" and path == db.gate.active) or (
            path == db.gate.journal and value.get("phase") == phase
        ):
            raise SystemExit("simulated process crash")

    monkeypatch.setattr(cutover, "atomic_json", interrupt)
    with pytest.raises(SystemExit):
        restore_copy(target)
    assert db.gate.intent.exists()
    monkeypatch.setattr(cutover, "atomic_json", atomic_json)
    maintenance.recover_maintenance(db.config)
    assert not db.gate.intent.exists()
    fresh = Database(db.config)
    try:
        from app.modules.notes.schema import notes

        with fresh.engine.connect() as c:
            assert c.scalar(select(notes.c.markdown).where(notes.c.id == nid)) == (
                "当前正文" if phase == "switching" else "备份正文"
            )
    finally:
        fresh.engine.dispose()
        db.gate.active.unlink(missing_ok=True)


def test_import_recovery_checks_existing_files_in_batches_and_ignores_other_epochs(client, db, sql_calls):
    from app.modules.transfer.schema import transfers

    nid = post(client, "/notes", title="已提交").json()["data"]["id"]
    aid = upload(client, nid, b"keep")
    abandoned = [uid() for _ in range(4)]
    committed, previous = uid(), uid()
    originals = [db.asset_root / key / "original" for key in [*abandoned, committed, previous]]
    for file in originals:
        file.parent.mkdir()
        file.write_bytes(b"pending")
    staging = db.config.root / "staging"
    files = [staging / f"import-{uid()}.zip" for _ in range(4)]
    for file in files:
        file.write_bytes(b"archive")
    for file in files[:3]:
        os.utime(file, (0, 0))
    with db.engine.begin() as conn:
        origin = dict(library_id=db.identity(conn)["id"], kind="import", created_at=now())
        for i, (state, ids) in enumerate([
            ("preview", [aid, *abandoned]), ("succeeded", [committed]), ("preview", [previous])
        ]):
            conn.execute(transfers.insert().values(
                **origin, id=uid(), epoch=client.epoch if i < 2 else uid(), state=state,
                payload_json=dict(file=files[i].name, notes=[dict(markdown="正文" * 10000)],
                                  asset_ids={nid: {str(j): raw for j, raw in enumerate(ids)}})))
        invalid = uid()
        conn.execute(transfers.insert().values(
            **origin, id=invalid, epoch=client.epoch, state="preview", payload_json={}))
    with pytest.raises(KeyError):
        recover_imports(db)
    assert all(file.exists() for file in [*originals, *files])
    with db.engine.begin() as conn:
        conn.execute(transfers.delete().where(transfers.c.id == invalid))

    sql_calls.clear()
    recover_imports(client.app.state.db)
    assert (db.asset_root / aid / "original").read_bytes() == b"keep"
    assert [file.exists() for file in originals] == [False] * len(abandoned) + [True, True]
    assert [file.exists() for file in files] == [True, True, False, True]
    assert sum("FROM assets " in query for query in sql_calls) == 1
    assert not any("transfer_requests.payload_json," in query and "JSON_EXTRACT" not in query.upper()
                   for query in sql_calls)


def test_interrupted_import_files_are_compensated_and_retry_keeps_ids(client, db, tmp_path):
    from app.modules.notes import service as notes

    blob = portable(
        tmp_path, [{"path": "a.md", "title": "A"}], {"a.md": b"![a](a.png)", "a.png": b"image"}
    )
    p = post(client, "/imports/prepare", archive_base64=blob).json()["data"]

    def fail_on_asset(tx, n, document):
        if "asset:" in n["markdown"]:
            raise RuntimeError("simulated rollback")

    notes.save_hooks.append(fail_on_asset)
    try:
        with pytest.raises(RuntimeError):
            post(client, f"/imports/{p['transfer_id']}/commit", preview_token=p["preview_token"])
    finally:
        notes.save_hooks.remove(fail_on_asset)
    from app.modules.transfer.schema import transfers

    with db.engine.connect() as c:
        payload = c.scalar(
            select(transfers.c.payload_json).where(transfers.c.id == p["transfer_id"])
        )
    aid = next(iter(next(iter(payload["asset_ids"].values())).values()))
    dest = db.asset_root / aid / "original"
    assert dest.exists()
    recover_imports(db)
    assert not dest.exists()
    r = post(client, f"/imports/{p['transfer_id']}/commit", preview_token=p["preview_token"])
    assert r.status_code == 200 and dest.read_bytes() == b"image"


def test_detached_assets_observe_grace_period_and_gc_preserves_active_refs(client, db):
    from app.worker.maintenance import collect, GRACE
    import time

    nid = post(client, "/notes").json()["data"]["id"]
    removed, retained = upload(client, nid), upload(client, nid)
    post(client, f"/notes/{nid}/assets/{removed}/detach", expected_revision="1")
    assert removed not in {
        a["id"] for a in client.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"]
    }
    started = time.time()
    collect(db, at=started)
    collect(db, at=started + GRACE - 1)
    assert client.get(f"/api/v1/assets/{removed}/download").status_code == 200
    collect(db, at=started + GRACE + 1)
    for _ in range(5):
        if not run_once(db):
            break
    assert client.get(f"/api/v1/assets/{removed}/download").content == b"data"
    info = post(client, "/deletion-previews/originals", asset_id=removed).json()["data"]
    assert not info["protected"]
    assert post(
        client, "/deletions/originals", asset_id=removed, preview_token=info["preview_token"]
    ).status_code == 200
    assert run_once(db)
    assert client.get(f"/api/v1/assets/{removed}/download").status_code == 410
    assert client.get(f"/api/v1/assets/{retained}/download").content == b"data"


def test_cleanup_expires_only_failed_uploads_and_rechecks_late_files(client, sql_calls):
    from app.modules.assets.schema import uploads
    from app.worker.maintenance import collect, GRACE

    db = client.app.state.db
    root = db.config.root
    journal = root / "runtime/cleanup-observations.json"
    nid = post(client, "/notes").json()["data"]["id"]
    ids = [post(client, "/uploads", note_id=nid, category="image", file_name="img", expected_bytes=2)
           .json()["data"]["upload_id"] for _ in range(8)]
    paths = [root / ("runtime" if i == 6 else "staging") / key for i, key in enumerate(ids)]
    initial = ["failed"] * 3 + ["cancelled", "cancelled", "receiving", "cancelled", "failed"]
    with db.engine.begin() as conn:
        for i, key in enumerate(ids):
            paths[i].write_bytes(b"x")
            conn.execute(update(uploads).where(uploads.c.id == key).values(
                state=initial[i], epoch=uid() if i == 7 else client.epoch,
                temp_key=str(paths[i].relative_to(root)) if i != 4 else None,
            ))

    def run(at, states, files, pending):
        sql_calls.clear()
        collect(db, at=at)
        assert json.loads(journal.read_text()) == {"epoch": client.epoch, "assets": {}, "uploads": pending}
        assert [i for i, path in enumerate(paths) if path.exists()] == files
        with db.engine.connect() as conn:
            current = dict(conn.execute(select(uploads.c.id, uploads.c.state)).all())
        assert [current[key] for key in ids] == states
        return sum(q.startswith("UPDATE uploads") for q in sql_calls)

    kept = [0, 1, 2, 4, 5, 6, 7]
    writes = [run(10, initial, kept, dict.fromkeys(ids[:3], 10))]
    paths[3].write_bytes(b"late")
    journal.unlink()
    writes.append(run(10 + GRACE, initial, kept, dict.fromkeys(ids[:3], 10 + GRACE)))
    expired = ["cancelled"] * 3 + initial[3:]
    writes.append(run(10 + 2 * GRACE, expired, kept[3:], {}))
    writes.append(run(11 + 2 * GRACE, expired, kept[3:], {}))
    assert writes == [0, 0, 1, 0]


def test_cleanup_releases_only_finished_export_pins_and_rolls_back_together(client, sql_calls):
    from sqlalchemy import delete, event
    from app.modules.transfer.schema import transfers
    from app.worker.maintenance import collect

    db = client.app.state.db
    nid = post(client, "/notes").json()["data"]["id"]
    free, held, ready = [upload(client, nid, name=f"{i}.txt") for i in range(3)]
    states = ["failed", "cancelled", "needs_confirmation", "succeeded"] * 2
    exports = [post(client, "/exports", kind="note_markdown", target_ids=[nid]).json()["data"]
               for _ in range(len(states) + 2)]
    remaining = [row["transfer_id"] for row in exports[-2:]]
    with db.engine.begin() as conn:
        for row, state in zip(exports, states + ["retry_wait", "failed"], strict=True):
            conn.execute(update(jobs).where(jobs.c.id == row["job_id"]).values(state=state))
        conn.execute(update(transfers).where(transfers.c.id == remaining[1]).values(epoch=uid()))
        conn.execute(update(assets).where(assets.c.id.in_([free, held])).values(state="delete_pending"))
        conn.execute(delete(refs).where(refs.c.asset_id.in_([free, held]), refs.c.ref_kind != "export"))
        conn.execute(delete(refs).where(refs.c.asset_id == free, refs.c.ref_owner_id.in_(remaining)))

    def read():
        with db.engine.connect() as conn:
            results = dict(conn.execute(select(transfers.c.id, transfers.c.state)).all())
            pins = set(conn.execute(select(refs.c.asset_id, refs.c.ref_owner_id).where(refs.c.ref_kind == "export")))
            deletion = list(conn.scalars(select(jobs.c.payload_json).where(jobs.c.type == "asset_delete")))
            return [results[e["transfer_id"]] for e in exports], pins, deletion

    def interrupt(conn, cursor, sql, *args):
        if sql.startswith("UPDATE transfer_requests"):
            raise RuntimeError("stop before recording the outcome")

    before = read()
    event.listen(db.engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="stop before"):
            collect(db)
    finally:
        event.remove(db.engine, "before_cursor_execute", interrupt)
    assert read() == before
    sql_calls.clear()
    collect(db)
    expected = (states + ["pending", "pending"], {(a, t) for a in (held, ready) for t in remaining},
                [{"asset_id": free}])
    assert read() == expected
    assert sum(q.startswith("DELETE FROM asset_refs") for q in sql_calls) == 1
    assert sum(q.startswith("UPDATE transfer_requests") for q in sql_calls) <= len(set(states))
    collect(db)
    assert read() == expected


def test_cleanup_keeps_referenced_keys_and_waits_for_all_provider_activity(client):
    from ai_commands import confirmed_post, enable
    from app.modules.ai.schema import providers, requests
    from app.worker.maintenance import collect, GRACE

    db = client.app.state.db
    enable(client)
    nid = post(client, "/notes", markdown="note").json()["data"]["id"]
    provider = post(client, "/providers", display_name="测试", kind="mock").json()["data"]["id"]
    rid = confirmed_post(client, "/ai/questions", question="note", provider_id=provider,
                         scope={"kind": "selected_notes", "note_ids": [nid]}).json()["data"]["request_id"]
    jid = post(client, f"/providers/{provider}/test", expected_revision="1").json()["data"]["job_id"]
    shared, retired, fresh = [db.config.root / "secrets" / uid() for _ in range(3)]
    for file in (shared, retired, fresh):
        file.write_bytes(b"fixture")
    for file in (shared, retired):
        os.utime(file, (10, 10))
    with db.engine.begin() as conn:
        conn.execute(update(providers).where(providers.c.id == provider).values(secret_ref=shared.name))
    for task, request in (("failed", "queued"), ("failed", "generating"), ("pending", "completed"),
                          ("running", "completed"), ("retry_wait", "completed"), ("succeeded", "completed")):
        with db.engine.begin() as conn:
            conn.execute(update(jobs).where(jobs.c.id == jid).values(state=task))
            conn.execute(update(requests).where(requests.c.id == rid).values(state=request))
        collect(db, at=10 + GRACE)
        assert retired.exists() == (task != "succeeded")
        assert shared.exists() and fresh.exists()


def test_cleanup_recovers_expired_export_and_reclaims_only_unreferenced_secrets(client, db):
    from app.worker.maintenance import collect, GRACE
    import time

    nid = post(client, "/notes").json()["data"]["id"]
    aid = upload(client, nid)
    export = post(client, "/exports", kind="note_markdown", target_ids=[nid]).json()["data"]
    with db.engine.begin() as c:
        c.execute(update(jobs).where(jobs.c.id == export["job_id"]).values(state="failed"))
    secret = db.config.root / "secrets" / uid()
    secret.write_text("abandoned synthetic secret")
    old = time.time() - GRACE - 10
    os.utime(secret, (old, old))
    collect(db)
    with db.engine.connect() as c:
        assert not c.scalar(
            select(refs.c.asset_id).where(refs.c.asset_id == aid, refs.c.ref_kind == "export")
        )
    assert not secret.exists() and (db.config.root / "secrets/session.key").exists()


def test_invalid_task_dates_and_views_return_validation_errors(client):
    assert client.get("/api/v1/tasks?view=invalid").status_code == 422
    assert (
        post(
            client, "/tasks", title="超出日期", plan_kind="day", plan_start="9999-12-31"
        ).status_code
        == 422
    )


def test_restore_quarantines_pending_local_cleanup_in_new_epoch(client, db, tmp_path):
    from app.modules.notes.schema import notes

    nid = post(client, "/notes", title="删除中的笔记").json()["data"]["id"]
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).status_code == 200
    target = tmp_path / "pending-cleanup.zip"
    maintenance.backup(db, target)
    from restore_trial import restore_trial

    with restore_trial(db, target, tmp_path) as fresh:
        # An old-epoch delete must never resume automatically in the restored copy.
        assert not run_once(fresh)
        with fresh.engine.connect() as c:
            assert c.scalar(select(notes.c.state).where(notes.c.id == nid)) == "deleting"
            job = c.execute(select(jobs).where(jobs.c.type == "delete")).mappings().one()
            assert job["epoch"] == client.epoch and job["cancel_requested"]
            assert job["state"] == "needs_confirmation" and job["attempt"] == 0


def test_restore_rejects_storage_paths_even_for_deleted_assets(client, db, tmp_path):
    from app.modules.transfer.archive import unpack

    nid = post(client, "/notes").json()["data"]["id"]
    upload(client, nid)
    target = tmp_path / "backup.zip"
    maintenance.backup(db, target)
    files = unpack(target)
    manifest = verify(files, "gulunote-backup")
    tables = json.loads(files["database.json"])
    tables["assets"][0].update(state="deleted", storage_key="/tmp/escape-original")
    files["database.json"] = json.dumps(tables).encode()
    files.pop("manifest.json")
    malicious = tmp_path / "malicious.zip"
    pack(malicious, files, manifest)
    from app.supervisor.cutover import current, preview

    before = current(db)
    with pytest.raises(Problem) as error:
        preview(db, "restore", malicious)
    assert current(db) == before and not db.gate.active.exists()
    assert error.value.code == "INVALID_BACKUP"
    assert not db.gate.intent.exists()


def test_portable_reference_links_unicode_spaces_and_escaped_paths_preserve_source():
    from app.modules.transfer.links import rewrite

    source = '[ref][x]\r\n\r\n[x]: <asset:abc> "标题"\r\n`[literal](asset:abc)`\r\n'
    assert rewrite(source, {"asset:abc": "assets/a%20b.png"}) == source.replace(
        "<asset:abc>", "<assets/a%20b.png>"
    )
    assert rewrite("[图](中文.png)", {"%E4%B8%AD%E6%96%87.png": "asset:abc"}) == "[图](asset:abc)"
    assert rewrite(r"[图](a\(1\).png)", {"a(1).png": "asset:abc"}) == "[图](asset:abc)"


def test_restore_uses_separate_admin_and_preserves_application_access(
    restore_copy,
    client, db, tmp_path, monkeypatch
):
    from dataclasses import replace
    from sqlalchemy.engine import make_url

    nid = post(client, "/notes", markdown="专用恢复账号").json()["data"]["id"]
    url = make_url(db.config.db_url)
    username = "review_restore_" + uid().replace("-", "")[:8]
    with db.engine.begin() as c:
        c.exec_driver_sql(
            "CREATE USER %s@'%%' IDENTIFIED BY %s", (username, "synthetic-test-password")
        )
        c.exec_driver_sql(
            "GRANT ALL PRIVILEGES ON `" + url.database + "`.* TO %s@'%%'", (username,)
        )
    app_url = url.set(username=username, password="synthetic-test-password").render_as_string(
        hide_password=False
    )
    app_db = Database(replace(db.config, db_url=app_url))
    monkeypatch.setenv("GULUNOTE_RESTORE_DB_URL", db.config.db_url)
    target = tmp_path / "application-backup.zip"
    try:
        maintenance.backup(app_db, target)
        restore_copy(target, account=username)
        fresh = Database(app_db.config)
        try:
            from app.modules.notes.schema import notes

            with fresh.engine.connect() as c:
                assert c.scalar(select(notes.c.markdown).where(notes.c.id == nid)) == "专用恢复账号"
        finally:
            fresh.engine.dispose()
    finally:
        db.gate.active.unlink(missing_ok=True)
        app_db.engine.dispose()
        with db.engine.begin() as c:
            c.exec_driver_sql("DROP USER %s@'%%'", (username,))


@pytest.mark.parametrize("valid", [True, False])
def test_isolated_thumbnail_keeps_original_for_valid_and_invalid_images(client, db, valid):
    import io
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(buffer, "PNG")
    content = buffer.getvalue() if valid else b"not an image"
    nid = post(client, "/notes").json()["data"]["id"]
    upload_id = post(
        client,
        "/uploads",
        note_id=nid,
        category="image",
        file_name="test.png",
        declared_mime="image/png",
        expected_bytes=len(content),
    ).json()["data"]["upload_id"]
    assert (
        client.put(
            f"/api/v1/uploads/{upload_id}/body",
            content=content,
            headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
        ).status_code
        == 200
    )
    aid = post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]
    assert run_once(db)
    assert client.get(f"/api/v1/assets/{aid}/download").content == content
    preview = client.get(f"/api/v1/assets/{aid}/thumbnail")
    assert preview.status_code == (200 if valid else 404)
