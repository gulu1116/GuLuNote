"""在独立副本上演练升级、恢复、故障重启和增量回退。"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, update
from app.core.errors import Problem
from app.core.types import uid, now
from app.infrastructure.db import Database
from app.infrastructure.schema import heads, jobs
from app.infrastructure.uow import internal
from app.main import create_app
from app.modules.ai.schema import batches, requests
from app.supervisor.backup import backup, restore
from app.supervisor.cutover import preview, release, current
from app.worker.jobs import enqueue
from app.worker.queue import claim
from api_client import bootstrap, command, data, get, post


@pytest.mark.parametrize("mode", ["upgrade", "restore"])
def test_offline_cutover_and_rollback(client, db, offline_copy, mode):
    from asset_commands import upload
    from note_commands import edit
    from trash_commands import recycle
    from app.modules.ai.schema import legacy_archives
    from app.modules.notes.schema import notes
    from app.supervisor.inventory import HEAD, OLD

    a, b, removed = [data(post(client, "/notes", title=t, markdown="初稿"))
                     for t in ("迁移样本", "归档样本", "已删除")]
    data(recycle(client, "note", removed["id"], removed["revision"]))
    body = "附件原件 🌙".encode()
    asset = upload(client, a["id"], body, declared_mime="text/plain")
    for i in (1, 2):
        edit(client, a, f"版本 {i} 📖  \n[附件](asset:{asset})\n", save_kind="manual")
    tag = data(post(client, "/tags", name="历史"))["id"]
    path = "/api/v1/notes/" + a["id"]
    data(client.patch(path + "/metadata", json=command(get(client, path), add_tag_ids=[tag])))
    data(post(client, "/tasks", title="关联", note_ids=[a["id"], b["id"]]))
    upgrade = mode == "upgrade"
    if upgrade:
        row = get(client, "/api/v1/notes/" + b["id"])
        stamp = now()
        with db.engine.begin() as conn:
            conn.execute(update(notes).where(notes.c.id == b["id"]).values(archived_at=stamp))
            conn.execute(legacy_archives.insert().values(
                id=b["id"], library_id=row["library_id"], folder_id=row["folder_id"], archived_at=stamp,
            ))
    with offline_copy(OLD if upgrade else HEAD, pairs=4 if upgrade else 3) as (source, schemas, before):
        assert before[2]["assets/" + asset + "/original"] == body
        assert len(before[1]["note_versions"]) >= 2
        if upgrade:
            exercise_upgrade(source, schemas)
        else:
            exercise_restore(source, schemas)


def history(client, db):
    from ai_commands import enable, review_mock_automation, send
    from library_state import drain

    boot = bootstrap(client)
    client.epoch = boot["library_epoch"]
    client.headers["x-csrf-token"] = boot["csrf_token"]
    enable(client)
    provider = review_mock_automation(client, db)["id"]
    note = data(post(client, "/notes", title="历史资料", markdown="两轮问答"))["id"]
    scope = dict(kind="selected_notes", note_ids=[note])
    ids, session = [], {}
    for i in range(2):
        turn = send(client, "/ai/questions", provider_id=provider, question=f"round {i}",
                    scope=scope, **session)
        drain(db)
        ids.append(turn["request_id"])
        session = {"session_id": turn["session_id"]}
    data(client.put(
        "/api/v1/ai/sessions/" + session["session_id"] + "/title",
        json={"operation_id": uid(), "library_epoch": client.epoch, "title": "renamed"},
    ))
    batch = send(client, "/ai/organization/batches", provider_id=provider, note_ids=[note])["id"]
    drain(db)
    info = get(client, "/api/v1/ai/organization/batches/" + batch)
    analysis = info["items"][0]["request_id"]

    def pending(tx):
        for kind in ("delete", "asset_delete", "history_prune", "ai_question"):
            enqueue(tx, kind, {}, uid())

    internal(db, client.epoch, pending)
    return ids, batch, analysis


def check_history(client, ids, batch, analysis):
    def data(path):
        return get(client, "/api/v1/ai/" + path)

    assert [r["id"] for r in data("history")["items"]] == ids
    session = data("sessions")["items"][0]
    assert session["count"] == 2 and session["title"] == "renamed"
    assert data("sessions?q=renamed")["items"] == [session]
    page = data("history?limit=1")
    assert page["items"][0]["id"] == ids[1]
    assert data("history?before_id=" + page["next_before"])["items"][0]["id"] == ids[0]
    assert data("organization/batches")["items"][0]["id"] == batch
    assert data("organization/batches/" + batch)["items"][0]["result"]["id"] == analysis
    assert [data("requests/" + rid)["id"] for rid in ids] == ids
    assert data("requests/" + analysis)["kind"] == "analysis"


def check_authority(db, directory):
    """生成旧格式和新格式两份数据表示，核对真实导出及带原回执的外来包。"""
    import json
    from copy import deepcopy
    from app.modules.transfer.archive import pack, unpack, verify
    from app.supervisor.backup import publish_backup
    from app.supervisor.inventory import OLD, encode, read_package

    schema, tables, files = current(db)
    library = tables["libraries"][0]
    common = {"library_id": library["id"], "epoch": library["epoch"]}
    secret, lease, upload, transfer, token = [uid() for _ in range(5)]
    stamp = encode(now())
    owner = tables["notes"][0]["id"]
    asset = uid()
    tables["provider_configs"].append(
        dict(
            library_id=library["id"],
            id=uid(),
            display_name="sample",
            kind="openai_compatible_chat_completions",
            endpoint="",
            model="sample",
            revision=1,
            secret_ref=secret,
            parameters_json={},
        )
    )
    tables["jobs"].append(
        dict(
            common,
            id=uid(),
            type="thumbnail",
            payload_version=1,
            payload_json={},
            dedupe_key=uid(),
            state="running",
            phase="running",
            attempt=1,
            max_attempts=3,
            run_after=stamp,
            lease_token=lease,
            lease_until=stamp,
            heartbeat_at=stamp,
            cancel_requested=False,
            progress_current=0,
            progress_total=1,
            last_error=None,
            result_json=None,
            created_at=stamp,
        )
    )
    tables["uploads"].append(
        dict(
            common,
            id=uid(),
            note_id=owner,
            category="document",
            original_name="x",
            declared_mime="text/plain",
            expected_bytes=1,
            received_bytes=None,
            sha256=None,
            state="new",
            receive_token=upload,
            temp_key=None,
            reserved_asset_id=asset,
            final_key=asset + "/original",
        )
    )
    tables["transfer_requests"].append(
        dict(
            common,
            id=uid(),
            kind="import",
            state="preview",
            payload_json={"token": transfer},
            result_key=None,
            job_id=None,
            created_at=stamp,
        )
    )
    receipt = dict(
        common,
        operation_id=uid(),
        request_hash="c" * 64,
        http_status=200,
        response_json={"items": [{"edit_token": token, "preview_token": transfer}]},
    )
    if schema != OLD:
        tables["uploads"][-1].update(capture_id=None, capture_authorization=None)
        receipt.update(route="POST /notes", local_only=False)
    tables["operation_receipts"].append(receipt)
    original = deepcopy(tables)
    path = directory / "redacted.zip"
    publish_backup((schema, tables, files), path)
    assert tables == original
    exported = unpack(path)
    for value in (secret, lease, upload, transfer, token):
        assert value.encode() not in exported["database.json"]
        assert value.encode().hex().encode() not in exported["database.sql"]
    manifest = verify(exported, "gulunote-backup")
    manifest["counts"] = {k: len(v) for k, v in tables.items()}
    pack(
        directory / "foreign.zip",
        {**files, "database.json": json.dumps(tables).encode(), "database.sql": b"not executed"},
        manifest,
    )
    _, restored, _ = read_package(directory / "foreign.zip")
    assert not restored["operation_receipts"]
    for value in (secret, lease, upload, transfer, token):
        assert value not in json.dumps(restored)
    print(schema, "credential fields, nested receipts, JSON, SQL, input unchanged OK")


def exercise_restore(db, schemas):
    from unittest.mock import patch
    from app.supervisor import cutover
    from app.infrastructure.runtime_gate import atomic_json
    from app.infrastructure.schema import receipts
    from app.worker.main import run_once

    check_authority(db, db.config.root / "backups")
    link = trashed_link(db, True)
    check_trashed_link(current(db), link)
    with db.engine.connect() as conn:
        epoch = db.identity(conn)["epoch"]
    with TestClient(create_app(db.config, management=True)) as client:
        ids, batch, analysis = history(client, db)
        check_history(client, ids, batch, analysis)
        check_trashed_link(current(db), link, client)
        old_session = client.get("/api/v1/bootstrap").json()["data"]["csrf_token"]
    path, origin = paired_origin(db)
    original_file = next(db.asset_root.glob("*/original"))
    hidden = original_file.with_name("absent")
    original_file.rename(hidden)
    try:
        with pytest.raises(Problem, match="original"):
            preview(db, "restore", path)
    finally:
        hidden.rename(original_file)
    report = preview(db, "restore", path)
    data = path.read_bytes()
    path.write_bytes(data + b"change")
    with pytest.raises(Problem, match="replaced"):
        restore(
            db, path, report["confirmation"], report=report, candidate=schemas[0], trial=schemas[1]
        )
    path.write_bytes(data)
    report = preview(db, "restore", path)
    with patch.object(cutover.shutil, "disk_usage", return_value=type("Space", (), {"free": 0})):
        with pytest.raises(Problem, match="Insufficient space"):
            restore(
                db,
                path,
                report["confirmation"],
                report=report,
                candidate=schemas[0],
                trial=schemas[1],
            )

    def before_switch(file, value):
        atomic_json(file, value)
        if file == db.gate.journal and value["phase"] == "switching":
            raise SystemExit("before switch")

    from app.supervisor import candidate

    def interrupt_batch(file, value):
        atomic_json(file, value)
        if file.parent.name == "candidate" and value.get("table") == "notes":
            raise SystemExit("batch checkpoint")

    with patch.object(candidate, "atomic_json", interrupt_batch), pytest.raises(SystemExit):
        restore(
            db, path, report["confirmation"], report=report, candidate=schemas[4], trial=schemas[5]
        )
    restart_twice(db.config)
    with (
        patch.object(cutover, "atomic_json", before_switch),
        pytest.raises(SystemExit, match="before switch"),
    ):
        restore(
            db,
            path,
            report["confirmation"],
            report=report,
            candidate=schemas[4],
            trial=schemas[5],
            resume=True,
        )
    print("interrupted candidate resumed after checkpoint verification")
    restart_twice(db.config)
    assert db.gate.read_active() == {} and cutover.read(db.gate.journal)["phase"] == "aborted"
    report = preview(db, "restore", path)

    def interrupt(file, value):
        atomic_json(file, value)
        if file == db.gate.active or (file == db.gate.journal and value["phase"] == "released"):
            raise SystemExit("power loss")

    with (
        patch.object(cutover, "atomic_json", interrupt),
        pytest.raises(SystemExit, match="power loss"),
    ):
        restore(
            db, path, report["confirmation"], report=report, candidate=schemas[0], trial=schemas[1]
        )
    db.engine.dispose()
    restart_twice(db.config)
    action = cutover.read(db.gate.journal)
    assert action["phase"] == "verified"
    active = Database(db.config)
    assert action["new"]["epoch"] != epoch
    with pytest.raises(Problem):
        claim(active)
    with pytest.raises(Problem):
        create_app(active.config)
    with (
        patch.object(cutover, "atomic_json", interrupt),
        pytest.raises(SystemExit, match="power loss"),
    ):
        release(active, action["id"])
    restart_twice(active.config)
    for _ in range(2):
        active.engine.dispose()
        active = Database(active.config)
        from app.desktop.roles import migrate

        migrate(cfg=active.config)
        verify_paired_origin(active, origin)
        with TestClient(create_app(active.config, management=True)) as client:
            assert (
                client.get("/api/v1/bootstrap").json()["data"]["library_epoch"]
                == action["new"]["epoch"]
            )
            client.cookies.set("gulunote_session", old_session)
            assert (
                client.post(
                    "/api/v1/notes",
                    headers={"x-csrf-token": old_session},
                    json={"library_epoch": epoch, "operation_id": uid()},
                ).status_code
                == 403
            )
            check_history(client, ids, batch, analysis)
            check_trashed_link(current(active), link, client)
        assert claim(active) is None and run_once(active) is False
        with active.engine.connect() as conn:
            assert not conn.execute(select(receipts)).first()
            assert all(
                r.epoch == epoch and r.state in ("succeeded", "needs_confirmation")
                for r in conn.execute(select(jobs))
            )
    with active.engine.connect() as conn:
        assert conn.scalar(select(heads.c.first_write_seq)) is None

    def interrupt_first(tx):
        enqueue(tx, "thumbnail", {}, uid())
        raise SystemExit("before commit")

    with pytest.raises(SystemExit):
        internal(active, action["new"]["epoch"], interrupt_first)
    restart_twice(active.config)
    assert claim(active) is None
    with active.engine.connect() as conn:
        assert conn.scalar(select(heads.c.first_write_seq)) is None
    internal(active, action["new"]["epoch"], lambda tx: enqueue(tx, "thumbnail", {}, uid()))
    active.engine.dispose()
    restart_twice(active.config)
    active = Database(active.config)
    with active.engine.connect() as conn:
        assert conn.scalar(select(heads.c.first_write_seq)) == action["new"]["watermark"] + 1
    pointer = active.gate.read_active()
    atomic_json(active.gate.active, {**pointer, "epoch": uid()})
    try:
        with pytest.raises(Problem):
            active.gate.check()
        with pytest.raises(Problem):
            create_app(active.config)
    finally:
        atomic_json(active.gate.active, pointer)
    with active.engine.begin() as conn:
        conn.execute(update(requests).values(library_id=uid()))
        conn.execute(update(batches).values(library_id=uid()))
    with TestClient(create_app(active.config, management=True)) as client:
        assert not client.get("/api/v1/ai/history").json()["data"]["items"]
        assert not client.get("/api/v1/ai/sessions").json()["data"]["items"]
        assert client.get("/api/v1/ai/requests/" + ids[0]).status_code == 404
        assert client.get("/api/v1/ai/organization/batches/" + batch).status_code == 404
    with active.engine.begin() as conn:
        conn.execute(update(requests).values(library_id=pointer["library_id"]))
        conn.execute(update(batches).values(library_id=pointer["library_id"]))
    print(
        "missing file, low space, stale package, pre-switch, mismatched pointer, foreign history OK"
    )
    print(
        "restore, history, sessions, rename, batches, old jobs, interrupted switch/release/first write OK"
    )
    exercise_rollback(active, action, schemas[2:4])
    active.engine.dispose()


def exercise_upgrade(db, schemas):
    from sqlalchemy import Engine, event, inspect
    from app.supervisor.backup import recover_maintenance
    from app.supervisor.candidate import isolated
    from app.supervisor.inventory import HEAD, OLD, inventory

    check_authority(db, db.config.root / "backups")
    link = trashed_link(db, False)
    from app.desktop.roles import migrate

    source = current(db)
    with pytest.raises(Problem, match="offline upgrade"):
        migrate(initialize_empty=True, cfg=db.config)
    assert current(db) == source
    check_trashed_link(source, link)
    assert source[0] == OLD
    original = inventory(*source[1:])
    pointer = db.gate.read_active()
    archives = source[1]["note_legacy_archives"]
    assert len(archives) == 1
    for index, stop in enumerate([3, 7]):
        count = 0

        def interrupt(conn, cursor, statement, params, context, many):
            nonlocal count
            if conn.engine.url.database != schemas[index * 2]:
                return
            sql = statement.strip().lower()
            if sql.startswith("alter table library_heads add column write_seq") or (
                count and sql.startswith(("alter table", "create table"))
            ):
                count += 1
                if count == stop:
                    raise RuntimeError("Interrupted DDL")

        event.listen(Engine, "after_cursor_execute", interrupt)
        try:
            report = preview(db, "upgrade")
            with pytest.raises(RuntimeError, match="Interrupted DDL"):
                restore(
                    db,
                    None,
                    report["confirmation"],
                    report=report,
                    candidate=schemas[index * 2],
                    trial=schemas[index * 2 + 1],
                )
        finally:
            event.remove(Engine, "after_cursor_execute", interrupt)
        with isolated(db, schemas[index * 2]) as partial:
            assert any(
                c["name"] == "write_seq" for c in inspect(partial).get_columns("library_heads")
            )
            with partial.connect() as conn:
                assert (
                    conn.exec_driver_sql("select version_num from alembic_version").scalar_one()
                    == OLD
                )
        for _ in range(2):
            recover_maintenance(db.config)
            assert db.gate.read_active() == pointer
            assert inventory(*current(db)[1:]) == original
        print("DDL failure", count, "unpublished, source equal after two recoveries")
    report = preview(db, "upgrade")
    active = restore(
        db, None, report["confirmation"], report=report, candidate=schemas[4], trial=schemas[5]
    )
    assert db.gate.read_active() == active["new"]
    new = Database(db.config)
    release(new, active["id"])
    revision, data, files = current(new)
    assert revision == HEAD and files == source[2]
    # The upgrade reads back the sanitized backup. No receipt may mark a legacy
    # version as prunable, and pre-capture assets only had note owners.
    defaults = {"note_versions": {"kind": "protected"}, "assets": {"capture_id": None}}
    for name in ["task_note_links", "note_tags", "note_versions", "assets", "folder_closure"]:
        expected = [row | defaults.get(name, {}) for row in source[1][name]]
        assert inventory({name: data[name]}, {}) == inventory({name: expected}, {}), name
    with TestClient(create_app(new.config, management=True)) as client:
        check_trashed_link(current(new), link, client)
        archive = client.get("/api/v1/ai/organization/legacy-archive").json()["data"]
        assert archive["note_ids"] == [archives[0]["id"]]
        note = client.get("/api/v1/notes/" + archives[0]["id"]).json()["data"]
        assert note["folder_id"] == archives[0]["folder_id"] and note["archived_at"]
    exercise_rollback(new, active, schemas[6:8])
    new.engine.dispose()
    print(f"{OLD} -> {HEAD} verified, archive, links, history and originals equal")


def trashed_link(db, broken):
    from app.core.types import name_parts, content_hash
    from app.modules.catalog.schema import folders, closure, sections
    from app.modules.notes.schema import notes
    from app.modules.tasks.schema import tasks, task_links
    from app.modules.assets.schema import assets

    folder, task, d = uid(), uid(), uid()
    with db.engine.begin() as c:
        lid = db.identity(c, identity_only=True)["id"]
        section, root = c.execute(
            select(sections.c.id, sections.c.root_folder_id).where(sections.c.code == "work")
        ).one()
        a = c.scalar(select(assets.c.owner_note_id))
        name, key, hash_ = name_parts("recycled")
        c.execute(
            folders.insert().values(
                id=folder,
                library_id=lid,
                section_id=section,
                parent_id=root,
                name=name,
                name_key=key,
                name_key_hash=hash_,
                is_root=False,
                state="active",
                revision=1,
            )
        )
        for parent, depth in [(folder, 0), (root, 1)]:
            c.execute(
                closure.insert().values(
                    library_id=lid, ancestor_id=parent, descendant_id=folder, depth=depth
                )
            )
        c.execute(
            notes.insert().values(
                id=d,
                library_id=lid,
                folder_id=folder,
                title="D",
                markdown="D",
                content_hash=content_hash("D", "D"),
                revision=1,
                is_favorite=False,
                is_pinned=False,
                state="active",
                created_at=now(),
                updated_at=now(),
            )
        )
        c.execute(
            tasks.insert().values(
                id=task,
                library_id=lid,
                title="A+D",
                description="",
                plan_kind="none",
                revision=1,
                created_at=now(),
                updated_at=now(),
            )
        )
        for note in [a, d]:
            c.execute(task_links.insert().values(task_id=task, note_id=note, is_broken=False))
        group = dict(state="trashed", trashed_at=now(), trash_group_id=folder, revision=2)
        c.execute(update(folders).where(folders.c.id == folder).values(**group))
        c.execute(update(notes).where(notes.c.id == d).values(**group))
        if broken:
            c.execute(update(task_links).where(task_links.c.note_id == d).values(is_broken=True))
    return task, a, d, folder, broken


def check_trashed_link(snapshot, link, client=None):
    task, a, d, group, broken = link
    rows = snapshot[1]
    edges = {r["note_id"]: r["is_broken"] for r in rows["task_note_links"] if r["task_id"] == task}
    assert edges == {a: False, d: broken}
    assert next(f["trash_group_id"] for f in rows["folders"] if f["id"] == group) == group
    assert next(n["trash_group_id"] for n in rows["notes"] if n["id"] == d) == group
    if client:
        assert client.get("/api/v1/notes/" + d).status_code == 410
        assert client.get("/api/v1/notes/" + a).status_code == 200
        listing = client.get("/api/v1/tasks").json()["data"]["items"]
        assert set(next(t["note_ids"] for t in listing if t["id"] == task)) == {a, d}
    print("A+D", edges, "group", group, "A 200 D 410" if client else "source")


def restart_twice(config):
    from app.supervisor.backup import recover_maintenance
    from app.platform import locks

    for _ in range(2):
        with open(config.root / "runtime/instance.lock", "a") as instance:
            locks.flock(instance, locks.LOCK_EX | locks.LOCK_NB)
            recover_maintenance(config)
        restarted = Database(config)
        restarted.verify()
        restarted.engine.dispose()


def exercise_rollback(active, action, schemas):
    from sqlalchemy import delete
    from app.infrastructure.schema import tombstones
    from app.modules.assets.schema import assets, refs
    from app.modules.notes.schema import notes
    from app.modules.catalog.schema import note_tags
    from app.modules.transfer.archive import sha
    from app.platform.files import durable_write
    from app.supervisor.inventory import read_package
    from app.supervisor.cutover import confirm_rollback

    epoch = action["new"]["epoch"]
    path = active.config.root / "backups" / action["id"] / "before.zip"
    data = b"synthetic increment"
    aid = uid()
    key = aid + "/original"
    durable_write(active.asset_root / key, data)
    with TestClient(create_app(active.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        added = client.post(
            "/api/v1/notes",
            json={"operation_id": uid(), "library_epoch": epoch, "title": "increment"},
            headers={"x-csrf-token": boot["csrf_token"]},
        ).json()["data"]["id"]

    def increment(tx):
        tx.conn.execute(
            assets.insert().values(
                id=aid,
                library_id=tx.lid,
                owner_note_id=added,
                storage_key=key,
                original_name="added.txt",
                mime="text/plain",
                bytes=len(data),
                sha256=sha(data),
                state="ready",
                thumbnail_status="none",
                created_at=now(),
            )
        )
        tx.conn.execute(refs.insert().values(asset_id=aid, ref_kind="explicit", ref_owner_id=added))
        note, tag = tx.conn.execute(select(note_tags.c.note_id, note_tags.c.tag_id).limit(1)).one()
        tx.conn.execute(
            delete(note_tags).where(note_tags.c.note_id == note, note_tags.c.tag_id == tag)
        )
        removed = tx.conn.scalar(
            select(notes.c.id).where(
                notes.c.state == "trashed", notes.c.trash_group_id == notes.c.id
            )
        )
        assert removed
        tx.conn.execute(delete(notes).where(notes.c.id == removed))
        tx.change("note", removed, 2, "delete")
        tx.conn.execute(
            tombstones.insert().values(
                library_id=tx.lid,
                epoch=tx.epoch,
                entity_type="note",
                entity_id=removed,
                delete_seq=tx.head["last_change_seq"],
                deleted_at=now(),
            )
        )
        return removed

    removed = internal(active, epoch, increment)
    report = preview(active, "rollback", path)
    for name, key_ in (
        ("notes", "added"),
        ("notes", "removed"),
        ("note_tags", "removed"),
        ("tombstones", "added"),
        ("assets", "added"),
        ("originals", "added"),
        ("operation_receipts", "added"),
    ):
        assert report["delta"][name][key_]
    record = restore(
        active, path, report["confirmation"], report=report, candidate=schemas[0], trial=schemas[1]
    )
    assert record["phase"] == "preserved" and active.gate.read_active() == action["new"]
    protected = active.config.root / "backups" / record["id"]
    _, rows, files = read_package(protected / "before.zip")
    assert files["assets/" + key] == (protected / "trial-originals" / key).read_bytes() == data
    assert added in {r["id"] for r in rows["notes"]}
    assert removed in {r["entity_id"] for r in rows["tombstones"]}
    assert not rows["operation_receipts"]
    with pytest.raises(Problem):
        confirm_rollback(active, record["id"], "stale")
    assert active.gate.read_active() == action["new"]
    result = confirm_rollback(active, record["id"], record["preservation_confirmation"])
    assert result["new"]["epoch"] != epoch
    rollback = Database(active.config)
    release(rollback, result["id"])
    restart_twice(active.config)
    _, rows, files = current(rollback)
    ids = {r["id"] for r in rows["notes"]}
    assert removed in ids and added not in ids and "assets/" + key not in files
    assert (active.asset_root / key).read_bytes() == data
    rollback.engine.dispose()
    print("rollback preserved notes, deleted note, tombstone, tag edge, originals, fresh epoch OK")


def paired_origin(db):
    """同一任务在源与整包中修订均为 2，正文修订均为 6。"""
    from app.core.types import content_hash, name_parts
    from app.modules.catalog.schema import tags, note_tags, sections
    from app.modules.tasks.schema import tasks, task_links
    from app.modules.notes.schema import notes

    a, b, c, task, first, second = [uid() for _ in range(6)]
    with db.engine.begin() as conn:
        library = db.identity(conn)["id"]
        folder = conn.scalar(select(sections.c.root_folder_id).where(sections.c.code == "work"))
        for nid in [a, b, c]:
            conn.execute(
                notes.insert().values(
                    id=nid,
                    library_id=library,
                    folder_id=folder,
                    title="paired",
                    markdown="copy",
                    content_hash=content_hash("paired", "copy"),
                    revision=6,
                    is_favorite=False,
                    is_pinned=False,
                    state="active",
                    created_at=now(),
                    updated_at=now(),
                )
            )
        conn.execute(
            tasks.insert().values(
                id=task,
                library_id=library,
                title="joint",
                description="",
                plan_kind="none",
                revision=2,
                created_at=now(),
                updated_at=now(),
            )
        )
        for nid in [a, c]:
            conn.execute(task_links.insert().values(task_id=task, note_id=nid, is_broken=False))
        for tid, label in [(first, "first"), (second, "second")]:
            n, k, h = name_parts(label)
            conn.execute(
                tags.insert().values(
                    id=tid, name=n, name_key=k, name_key_hash=h, revision=1, library_id=library
                )
            )
            conn.execute(note_tags.insert().values(note_id=a, tag_id=tid, library_id=library))
    path = backup(db, db.config.root / "backups/history.zip")
    with db.engine.begin() as conn:
        conn.execute(
            update(task_links)
            .where(task_links.c.task_id == task, task_links.c.note_id == c)
            .values(note_id=b)
        )
        conn.execute(
            note_tags.delete().where(note_tags.c.note_id == a, note_tags.c.tag_id == second)
        )
        conn.execute(
            update(notes)
            .where(notes.c.id == a)
            .values(markdown="source", content_hash=content_hash("paired", "source"))
        )
    with TestClient(create_app(db.config, management=True)) as client:
        old_task = next(
            r for r in client.get("/api/v1/tasks").json()["data"]["items"] if r["id"] == task
        )
        changed, same = [client.get("/api/v1/notes/" + nid).json()["data"] for nid in [a, b]]
    assert set(old_task["note_ids"]) == {a, b} and changed["tags"] == ["first"]
    return path, (old_task, changed, same, c, first)


def verify_paired_origin(db, origin):
    old_task, changed, same, c, tag = origin
    before = current(db)
    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers["x-csrf-token"] = boot["csrf_token"]

        def denied(path, row, data, method="PUT"):
            payload = dict(
                library_id=boot["library_id"],
                library_epoch=boot["library_epoch"],
                operation_id=uid(),
                edit_token=row["edit_token"],
                **data,
            )
            response = client.request(method, "/api/v1/" + path, json=payload)
            assert response.status_code == 409, (path, response.text)
            print(path, response.json()["meta"]["request_id"], response.json()["error"]["code"])

        task = next(
            r
            for r in client.get("/api/v1/tasks").json()["data"]["items"]
            if r["id"] == old_task["id"]
        )
        assert task["revision"] == old_task["revision"] == "2"
        assert set(task["note_ids"]) == {changed["id"], c}
        path = "tasks/" + task["id"]
        denied(
            path,
            old_task,
            dict(title="old", expected_revision="2", note_ids=[*old_task["note_ids"], c]),
        )
        denied(path + "/completion", old_task, dict(completed=True, expected_revision="2"))
        for row in [changed, same]:
            path = "notes/" + row["id"]
            fresh = client.get("/api/v1/" + path).json()["data"]
            assert fresh["revision"] == row["revision"] == "6"
            assert (fresh["state_hash"] == row["state_hash"]) == (row is same)
            denied(
                path + "/content",
                row,
                dict(
                    writer_id=uid(),
                    client_seq="8",
                    base_revision="6",
                    base_content_hash=row["content_hash"],
                    save_kind="auto",
                    title="paired",
                    markdown="old",
                ),
            )
        assert set(client.get("/api/v1/notes/" + changed["id"]).json()["data"]["tags"]) == {
            "first",
            "second",
        }
        path = "notes/" + changed["id"]
        denied(path + "/title", changed, dict(expected_revision="6", title="old"))
        denied(
            path + "/move",
            changed,
            dict(expected_revision="6", target_folder_id=changed["folder_id"]),
            "POST",
        )
        denied(path + "/tags", changed, dict(expected_revision="6", tag_ids=[tag]))
    assert before == current(db)
    print("paired task 2 AB/AC, note 6 A/AB and same content, snapshot unchanged")
