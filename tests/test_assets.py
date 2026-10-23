from app.core.types import uid
from app.modules.notes.document_parser import parse
from test_notes import post


def test_upload_hash_replay_and_history(client):
    c = client
    nid = post(c, "/notes").json()["data"]["id"]
    u = post(
        c,
        "/uploads",
        note_id=nid,
        category="image",
        file_name="odd.img",
        declared_mime="image/unknown",
        expected_bytes=7,
    ).json()["data"]["upload_id"]
    body = c.put(
        "/api/v1/uploads/" + u + "/body",
        content=b"picture",
        headers={"content-type": "application/octet-stream", "x-library-epoch": c.epoch},
    )
    assert body.status_code == 200
    aid = post(c, f"/uploads/{u}/complete").json()["data"]["asset_id"]
    assert post(c, f"/uploads/{u}/complete").json()["data"]["asset_id"] == aid
    assert c.get(f"/api/v1/assets/{aid}/download").content == b"picture"
    writer = uid()

    def save(seq, body):
        return c.put(
            f"/api/v1/notes/{nid}/content",
            json=dict(
                operation_id=uid(),
                library_epoch=c.epoch,
                writer_id=writer,
                client_seq=str(seq),
                base_revision="1",
                save_kind="manual",
                title="测试",
                markdown=body,
            ),
        )

    assert save(1, f"![图](asset:{aid})").status_code == 200
    assert save(2, "removed").status_code == 200
    assert c.get(f"/api/v1/assets/{aid}/download").content == b"picture"
    assert (
        post(
            c,
            "/uploads",
            note_id=nid,
            category="attachment",
            file_name="big",
            expected_bytes=5242881,
        ).status_code
        == 413
    )
    other = post(c, "/notes", markdown=f"![other](asset:{aid})")
    assert other.status_code == 422


def test_parser_excludes_code():
    id = uid()
    assert parse(f"```md\n![fake](asset:{id})\n```")[1] == set()
    assert parse(f"![real](asset:{id})")[1] == {id}


def test_pending_image_survives_long_offline_draft_then_can_be_collected(client, db):
    import time
    from app.worker.maintenance import collect, GRACE
    from app.worker.main import run_once

    nid = post(client, "/notes").json()["data"]["id"]
    upload = post(
        client,
        "/uploads",
        note_id=nid,
        category="image",
        file_name="offline.img",
        expected_bytes=7,
    ).json()["data"]["upload_id"]
    assert (
        client.put(
            f"/api/v1/uploads/{upload}/body",
            content=b"picture",
            headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
        ).status_code
        == 200
    )
    aid = post(client, f"/uploads/{upload}/complete").json()["data"]["asset_id"]
    started = time.time()
    for days in [0, 2, 4, 30]:
        collect(db, at=started + days * GRACE)
    assert client.get(f"/api/v1/assets/{aid}/download").content == b"picture"
    saved = client.put(
        f"/api/v1/notes/{nid}/content",
        json=dict(
            operation_id=uid(),
            library_epoch=client.epoch,
            writer_id=uid(),
            client_seq="1",
            base_revision="1",
            save_kind="auto",
            title="离线草稿",
            markdown=f"![离线图片](asset:{aid})",
        ),
    )
    assert saved.status_code == 200, saved.text
    # Once the synchronized reference is removed, the regular grace period applies.
    assert (
        client.put(
            f"/api/v1/notes/{nid}/content",
            json=dict(
                operation_id=uid(),
                library_epoch=client.epoch,
                writer_id=uid(),
                client_seq="1",
                base_revision="2",
                save_kind="auto",
                title="离线草稿",
                markdown="已移除图片",
            ),
        ).status_code
        == 200
    )
    collect(db, at=started + 31 * GRACE)
    collect(db, at=started + 33 * GRACE)
    for _ in range(5):
        if not run_once(db):
            break
    assert client.get(f"/api/v1/assets/{aid}/download").status_code == 410
