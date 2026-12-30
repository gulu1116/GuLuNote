from datetime import timedelta
from sqlalchemy import select, update
from app.core.types import uid, now
from app.infrastructure.uow import internal
from app.infrastructure.schema import settings
from app.modules.notes.schema import notes
from app.modules.catalog.schema import folders
from app.modules.notes.retention import expire
from api_client import bootstrap, post
from trash_commands import recycle
from library_state import drain_cleanup as drain
from note_commands import original


def configure(client, days, revision="0"):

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


def test_expiry_checks_whole_subtrees_before_removing_disjoint_groups(client, db):
    from datetime import timezone
    from sqlalchemy import event
    from app.infrastructure.schema import jobs
    from app.modules.catalog.schema import closure

    parent = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    at = now().replace(microsecond=0)
    cutoff = at - timedelta(days=30)
    old = cutoff - timedelta(seconds=10)
    groups = []
    for i in range(11):
        root = post(client, "/folders", parent_id=parent, name=str(i)).json()["data"]["id"]
        child = post(client, "/folders", parent_id=root, name="nested").json()["data"]["id"]
        nid = post(client, "/notes", folder_id=child).json()["data"]["id"]
        groups.append((root, child, nid))
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        conn.execute(settings.insert().values(library_id=lid, key="trash_retention_days",
                                              value_json=30, revision=1))
        for i, (root, child, nid) in enumerate(groups):
            conn.execute(update(folders).where(folders.c.id.in_([root, child])).values(
                state="trashed", trash_group_id=root, trashed_at=old))
            conn.execute(update(notes).where(notes.c.id == nid).values(
                state="trashed", trash_group_id=root, trashed_at=old))
            if i < 8:
                table, target = (notes, nid) if i < 4 else (folders, child)
                fields = [dict(trashed_at=cutoff), dict(trashed_at=None),
                          dict(state="active"), dict(state="deleting")][i % 4]
                conn.execute(update(table).where(table.c.id == target).values(**fields))
            elif i == 8:
                conn.execute(closure.insert().values(library_id=lid, ancestor_id=root,
                                                     descendant_id=uid(), depth=1))
            else:
                # Both directions of overlap. Process either the child or parent first.
                delta = timedelta(seconds=-1 if i == 9 else 1)
                conn.execute(update(folders).where(folders.c.id == child).values(
                    trash_group_id=child, trashed_at=old + delta))
                conn.execute(update(notes).where(notes.c.id == nid).values(trash_group_id=nid))

    calls = []
    event.listen(db.engine, "before_cursor_execute", lambda c, cur, q, *a: calls.append(q))
    assert internal(db, client.epoch, lambda tx: expire(tx, at.replace(tzinfo=timezone.utc).timestamp())) == 2
    with db.engine.connect() as conn:
        queues = conn.scalars(select(jobs.c.payload_json).where(jobs.c.type == "delete"))
        assert {tuple(job["notes"]): set(job["folders"]) for job in queues} == {
            (groups[9][2],): {groups[9][1]}, (groups[10][2],): set(groups[10][:2]),
        }
        assert conn.scalar(select(folders.c.state).where(folders.c.id == groups[9][0])) == "trashed"
    assert sum("folder_closure" in q for q in calls) <= 4


def test_worker_expiry_cleans_only_writing_data_of_permanently_deleted_notes(client, db):
    import subprocess
    import sys
    from pathlib import Path

    import app
    from app.modules.writing.schema import drafts, goals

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


def test_card_withdrawal_keeps_other_kinds_personal_text_and_unrelated_originals(db):
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.schema import knowledge_cards as cards
    from app.modules.ai.withdrawal import forget

    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        common = dict(library_id=tx.lid, epoch=tx.epoch, created_at=now(), updated_at=now(),
                      request_id=uid(), body="generated", revision=1, title="review",
                      kind="study", scope_json={}, note_id=None)
        for kind in ("note", "habit", "pdf"):
            key = 'x%_\\a"' + kind
            hit = dict(kind=kind, id=key, note_id=key if kind == "note" else uid(), title="target")
            keep = dict(kind="task", id=key if kind != "note" else uid(), note_id=uid(), title="keep")
            older = dict(body="old", sources=[keep, hit])
            other = dict(body="keep", sources=[keep])
            rows = []
            for label in ("live", "old", "unrelated", "owner"):
                owner = label == "owner" and kind == "note"
                history = [other, older] if label == "old" else [other]
                rows.append(dict(common, id=uid(), slot=kind+label, note_id=key if owner else None,
                                 sources_json=[keep, hit] if label == "live" else [keep],
                                 payload_json=dict(user_notes=key, history=history)))
            conn.execute(cards.insert(), rows)
            forget(tx, kind, [uid(), key])
            query = select(cards).where(cards.c.request_id == common["request_id"])
            actual = {r.slot: r for r in conn.execute(query)}
            for item in rows:
                slot = item["slot"]
                row = actual[slot]
                cleared = slot.endswith("live") or item["note_id"] == key
                assert row.body == ("" if cleared else "generated")
                assert row.revision == 1 + (cleared or slot.endswith("old"))
                assert row.payload_json["user_notes"] == key and row.payload_json["history"] == [other]
                assert row.sources_json[0] == keep
                if slot.endswith("live"):
                    assert row.sources_json[1]["title"] == "来源已删除"


def test_card_redaction_keeps_personal_json_and_removes_shared_history_only_once(client, sql_calls):
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.schema import knowledge_cards as cards
    from app.modules.ai.withdrawal import forget

    db = client.app.state.db
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        first, second, other = uid(), uid(), uid()
        a, b, keep = (dict(note_id=n, excerpt=n, path=[n], title=n) for n in (first, second, other))
        safe = dict(a, title="来源已删除", path=[], excerpt="")
        user = dict(user_notes="自己写的 𠮷", scope_ref={"ids": [other, None]}, paused=False, interval=3, due_date=None)
        shared, prior = dict(sources=[a, b], body="撤下"), dict(sources=[keep], body="独立")
        common = dict(library_id=tx.lid, epoch=tx.epoch, created_at=now(), updated_at=now(),
                      kind="project", revision=3, scope_json={}, body="摘要", title="标题", slot="0")
        rows = [dict(common, id=uid(), request_id=uid(), sources_json=[a, keep, a], payload_json=dict(
            user, answer="撤下", history=[shared, prior, shared, prior, shared])) for _ in range(257)]
        conn.execute(cards.insert(), rows)
        sql_calls.clear()
        forget(tx, "note", [second, first])
        for card in conn.execute(select(cards)):
            assert card.title == "标题" and card.body == "" and card.revision == 5
            assert card.sources_json == [safe, keep, safe]
            assert card.payload_json == dict(user, history=[prior, prior], source_deleted=True)
            assert card.payload_json["source_deleted"] is True and card.payload_json["paused"] is False
        assert sum(q.startswith("UPDATE knowledge_cards ") for q in sql_calls) == 2


def test_withdrawal_cannot_remove_the_wrong_history_entry_if_sources_are_missing(db):
    import pytest
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.schema import knowledge_cards as cards
    from app.modules.ai.withdrawal import forget

    note = uid()
    history = [{"body": "缺少来源"}, {"body": "撤下", "sources": [{"note_id": note}]}]
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        conn.execute(cards.insert().values(
            library_id=tx.lid, epoch=tx.epoch, id=uid(), request_id=uid(), created_at=now(), updated_at=now(),
            slot="0", kind="project", revision=4, scope_json={}, body="摘要", title="标题", sources_json=[],
            payload_json={"history": history}))
    with pytest.raises(KeyError, match="sources"), db.engine.begin() as conn:
        forget(locked_tx(db, conn), "note", [note])
    with db.engine.connect() as conn:
        assert conn.execute(select(cards.c.payload_json, cards.c.revision)).one() == ({"history": history}, 4)


def test_withdrawal_skips_unrelated_payloads_and_matches_each_padded_batch(db):
    from sqlalchemy import event
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.schema import knowledge_cards as cards, batches
    from app.modules.ai.withdrawal import delete_notes

    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        common = dict(library_id=tx.lid, epoch=tx.epoch, created_at=now())
        a, b, other = uid(), uid(), uid()
        ref = dict(note_id=other, title=a)
        for nid in (a, b, other):
            conn.execute(cards.insert().values(
                **common, id=uid(), request_id=uid(), kind="study", title=a, slot="review",
                note_id=None, sources_json=[dict(note_id=nid)], scope_json={}, body=a,
                payload_json={"user_notes": a}, revision=1, updated_at=now()))
            conn.execute(batches.insert().values(
                **common, id=uid(), provider_id=uid(),
                items_json=[ref, dict(note_id=nid + "  ", title=nid)]))

        fetched = []

        def watch(c, cursor, sql, *args):
            if sql.startswith("SELECT") and ("FROM knowledge_cards" in sql or "FROM ai_organization_batches" in sql):
                fetched.append(cursor.rowcount)

        event.listen(conn, "after_cursor_execute", watch)
        delete_notes(tx, [a, b])
        event.remove(conn, "after_cursor_execute", watch)
        results = list(conn.scalars(select(batches.c.items_json)))
        assert all(items[0] == ref for items in results)
        assert {s["note_id"]: s["title"] for _, s in results} == {
            a + "  ": "已删除笔记", b + "  ": "已删除笔记", other + "  ": other,
        }
        assert fetched == [2, 2]


def test_batch_redaction_preserves_item_positions_and_rolls_back_missing_keys(client, sql_calls):
    import pytest
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.schema import batches, operations
    from app.modules.ai.withdrawal import delete_notes

    db = client.app.state.db
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        common = dict(library_id=tx.lid, epoch=tx.epoch, created_at=now())
        note, operation = uid(), uid()
        conn.execute(operations.insert().values(
            **common, id=operation, note_id=note, request_id=uid(), state="applied", payload_json={}))
        keep = dict(note_id=uid(), title=note, extra=[None, False, "原文"])
        drop = dict(note_id=note + " ", title="撤下", request_id=uid())
        redacted = {**drop, "title": "已删除笔记"}
        batch = dict(common, provider_id=uid())
        group = [uid() for _ in range(257)]
        other, invalid = uid(), uid()
        expected = dict.fromkeys(group, [redacted, keep, redacted])
        expected[other] = [keep, redacted]
        conn.execute(batches.insert(), [
            dict(batch, id=bid, items_json=[drop, keep, drop]) for bid in group
        ] + [
            dict(batch, id=other, items_json=[keep, drop]),
            dict(batch, id=invalid, items_json=[{"title": "缺少标识"}, drop]),
        ])

        def stored():
            return dict(conn.execute(select(batches.c.id, batches.c.items_json)).all())

        before = stored()
        with pytest.raises(KeyError, match="note_id"), conn.begin_nested():
            delete_notes(tx, [note])
        assert stored() == before
        assert conn.scalar(select(operations.c.id)) == operation
        conn.execute(batches.delete().where(batches.c.id == invalid))
        sql_calls.clear()
        delete_notes(tx, [note])
        assert stored() == expected
        assert conn.scalar(select(operations.c.id)) is None
        assert sum(q.startswith("UPDATE ai_organization_batches ") for q in sql_calls) == 3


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
