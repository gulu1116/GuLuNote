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
