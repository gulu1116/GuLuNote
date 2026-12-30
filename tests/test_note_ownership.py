from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.types import content_hash, uid
from app.modules.notes.schema import versions
from api_client import post


def _version(note_id, library_id, body, year=2020):
    return dict(
        id=uid(), library_id=library_id, note_id=note_id, title="原文", markdown=body, kind="manual",
        operation_id=uid(), created_at=datetime(year, 1, 1), content_hash=content_hash("原文", body),
    )


@pytest.mark.parametrize("local", [False, True])
def test_manual_snapshot_compares_only_the_latest_in_this_library(client, db, local):
    note = post(client, "/notes", title="原文", markdown="A").json()["data"]
    path = "/api/v1/notes/" + note["id"]
    row = client.get(path).json()["data"]
    previous = _version(note["id"], row["library_id"], "B")
    foreign = _version(note["id"], uid(), "其他" if local else "B", 2090)
    with db.engine.begin() as conn:
        if local:
            conn.execute(versions.insert(), previous)
        conn.execute(versions.insert(), foreign)
    save = dict(
        operation_id=uid(), library_epoch=client.epoch, library_id=row["library_id"],
        writer_id=uid(), client_seq="1", base_revision=row["revision"], base_content_hash=row["content_hash"],
        edit_token=row["edit_token"], title="原文", markdown="B", save_kind="manual",
    )
    result = client.put(path + "/content", json=save)
    assert result.status_code == 200
    receipt = result.json()["data"]
    replay = client.put(path + "/content", json=save)
    assert replay.headers["x-operation-replayed"] == "true"
    assert replay.json()["data"] == receipt
    assert receipt["snapshot_created"] is not local
    assert bool(receipt["snapshot_id"]) is not local
    visible, = client.get(path + "/versions").json()["data"]["items"]
    assert visible["id"] == (previous["id"] if local else receipt["snapshot_id"])
    assert client.get(path + "/versions/" + visible["id"]).json()["data"]["markdown"] == "B"
    with db.engine.connect() as conn:
        assert conn.execute(select(versions).where(versions.c.id == foreign["id"])).mappings().one() == foreign


@pytest.mark.parametrize("kind", ["version", "tag", "link"])
def test_permanent_delete_leaves_unowned_rows_intact(client, db, kind):
    from app.modules.assets.schema import links
    from app.modules.catalog.schema import note_tags
    from app.worker.main import run_once

    note = post(client, "/notes", title="原文", markdown="A").json()["data"]
    nid, lid, foreign = note["id"], note["library_id"], uid()
    if kind == "version":
        table = versions
        owned, other = _version(nid, lid, "正文"), _version(nid, foreign, "其他")
    elif kind == "tag":
        table = note_tags
        owned, other = [dict(note_id=nid, tag_id=uid(), library_id=key) for key in (lid, foreign)]
    else:
        table = links
        owned, other = [dict(source_id=nid, target_id=uid(), library_id=key) for key in (lid, foreign)]
    with db.engine.begin() as conn:
        conn.execute(table.insert(), [owned, other])
    preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()["data"]
    operation = dict(operation_id=uid(), preview_token=preview["preview_token"])
    result = post(client, "/deletions", **operation)
    assert result.status_code == 200
    assert post(client, "/deletions", **operation).headers["x-operation-replayed"] == "true"
    assert run_once(db)
    assert client.get("/api/v1/notes/" + nid).status_code == 410
    with db.engine.connect() as conn:
        assert conn.execute(select(table)).mappings().all() == [other]


def test_save_cursor_is_scoped_to_library_epoch_writer_and_note(client, db):
    from app.infrastructure.schema import cursors

    first, second = [post(client, "/notes", title=t).json()["data"] for t in ("甲", "乙")]
    lid, epoch, nid = first["library_id"], client.epoch, first["id"]
    writer, peer = uid(), uid()
    maximum = (1 << 64) - 1
    prior = {(uid(), epoch, writer, nid): maximum, (lid, uid(), writer, nid): maximum}

    def save(note, wid, seq, *, stale=False):
        path = "/api/v1/notes/" + note["id"]
        row = client.get(path).json()["data"]
        payload = dict(
            library_id=lid, library_epoch=epoch, operation_id=uid(), writer_id=wid, client_seq=str(seq),
            base_revision=row["revision"], edit_token=row["edit_token"], base_content_hash=row["content_hash"],
            title=row["title"], markdown=str(seq), save_kind="manual" if stale else "auto",
        )
        reply = client.put(path + "/content", json=payload)
        if stale:
            assert reply.status_code == 409
            assert reply.json()["error"]["code"] == "STALE_CLIENT_OPERATION"
            assert client.get(path).json()["data"] == row
            assert not client.get(path + "/versions").json()["data"]["items"]
        else:
            assert reply.status_code == 200
            assert reply.json()["data"]["accepted_client_seq"] == str(seq)
            assert client.put(path + "/content", json=payload).headers["x-operation-replayed"] == "true"

    with db.engine.begin() as conn:
        conn.execute(cursors.insert(), [
            dict(library_id=lib, epoch=gen, writer_id=w, note_id=n, last_seq=value)
            for (lib, gen, w, n), value in prior.items()
        ])
    save(first, writer, 0)
    save(first, writer, 7)
    save(first, writer, 7, stale=True)
    save(first, writer, 2, stale=True)
    save(second, writer, 1)
    save(first, peer, 1)
    save(first, writer, maximum)
    save(first, writer, maximum, stale=True)
    with db.engine.connect() as conn:
        assert {tuple(row[:4]): row.last_seq for row in conn.execute(select(cursors))} == {
            **prior, (lid, epoch, writer, nid): maximum, (lid, epoch, writer, second["id"]): 1,
            (lid, epoch, peer, nid): 1,
        }


@pytest.mark.parametrize("action", ["legacy", "delete", "merge"])
def test_removing_a_tag_updates_only_local_notes_and_retains_unowned_links(client, db, action):
    from app.modules.catalog.schema import note_tags
    from app.modules.notes.schema import notes

    src, dest = [post(client, "/tags", name=name).json()["data"]["id"] for name in ("源", "保留")]
    local, other = [post(client, "/notes", title=t).json()["data"] for t in ("同库", "异库")]
    nid, lid = local["id"], local["library_id"]
    foreign = dict(note_id=other["id"], tag_id=src, library_id=uid())
    with db.engine.begin() as conn:
        conn.execute(notes.update().where(notes.c.id == other["id"]).values(library_id=foreign["library_id"]))
        conn.execute(note_tags.insert(), [dict(note_id=nid, tag_id=src, library_id=lid), foreign])
        read_other = select(notes).where(notes.c.id == other["id"])
        before = conn.execute(read_other).one()
    path = "/tags/" + src + ("/delete" if action == "legacy" else "/changes")
    fields = dict(expected_revision="1")
    if action != "legacy":
        fields.update(action=action, target="保留" if action == "merge" else "")
        preview = post(client, path, **fields).json()["data"]
        assert preview["notes"] == 1
        fields.update(confirmation=preview["confirmation"])
    fields.update(operation_id=uid())
    reply = post(client, path, **fields)
    assert reply.status_code == 200
    assert post(client, path, **fields).headers["x-operation-replayed"] == "true"
    current = client.get("/api/v1/notes/" + nid).json()["data"]
    assert current["revision"] == "2"
    assert current["tag_ids"] == ([dest] if action == "merge" else [])
    with db.engine.connect() as conn:
        assert conn.execute(read_other).one() == before
        remaining = select(note_tags).where(note_tags.c.tag_id == src)
        assert conn.execute(remaining).mappings().all() == [foreign]
