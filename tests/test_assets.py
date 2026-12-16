from app.core.types import uid
from app.modules.notes.document_parser import parse
from test_notes import post


def test_upload_hash_replay_and_history(client, db):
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
        row = c.get(f"/api/v1/notes/{nid}").json()["data"]
        return c.put(
            f"/api/v1/notes/{nid}/content",
            json=dict(
                operation_id=uid(),
                library_epoch=c.epoch,
                writer_id=writer,
                client_seq=str(seq),
                base_revision=row["revision"], base_content_hash=row["content_hash"],
                library_id=row["library_id"], edit_token=row["edit_token"],
                save_kind="manual",
                title="测试",
                markdown=body,
            ),
        )

    snapshot = save(1, f"![图](asset:{aid})").json()["data"]["snapshot_id"]
    assert save(2, "removed").status_code == 200
    from test_note_recovery import scope
    url = f"/api/v1/notes/{nid}"
    row = c.get(url).json()["data"]
    args = dict(scope(row), version_id=snapshot, current_revision=row["revision"])
    token = c.post(url + "/restore-preview", json=dict(args, operation_id=uid())).json()["data"]
    assert token["missing"] == []
    original = db.asset_root / aid / "original"
    try:
        original.write_bytes(b"corrupt")
        refused = c.post(url + "/restore", json=dict(args, operation_id=uid(),
                         preview_token=token["preview_token"]))
        assert refused.status_code == 409 and c.get(url).json()["data"] == row
        original.unlink()
        assert c.post(url + "/restore-preview", json=dict(
            args, operation_id=uid())).json()["data"]["missing"] == [aid]
    finally:
        original.write_bytes(b"picture")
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
    row = client.get(f"/api/v1/notes/{nid}").json()["data"]
    saved = client.put(
        f"/api/v1/notes/{nid}/content",
        json=dict(
            operation_id=uid(),
            library_epoch=client.epoch,
            writer_id=uid(),
            client_seq="1",
            base_revision="1", base_content_hash=row["content_hash"],
            library_id=row["library_id"], edit_token=row["edit_token"],
            save_kind="auto",
            title="离线草稿",
            markdown=f"![离线图片](asset:{aid})",
        ),
    )
    assert saved.status_code == 200, saved.text
    row = client.get(f"/api/v1/notes/{nid}").json()["data"]
    assert (
        client.put(
            f"/api/v1/notes/{nid}/content",
            json=dict(
                operation_id=uid(),
                library_epoch=client.epoch,
                writer_id=uid(),
                client_seq="1",
                base_revision="2", base_content_hash=row["content_hash"],
                library_id=row["library_id"], edit_token=row["edit_token"],
                save_kind="auto",
                title="离线草稿",
                markdown="已移除图片",
            ),
        ).status_code
        == 200
    )
    collect(db, at=started + 31 * GRACE)
    collect(db, at=started + 33 * GRACE)
    assert client.get(f"/api/v1/assets/{aid}/download").status_code == 200
    token = post(client,"/deletion-previews/originals",asset_id=aid).json()["data"]["preview_token"]
    writer = uid()

    def pin(ids):
        return client.put(f"/api/v1/notes/{nid}/draft-assets", json=dict(
            operation_id=uid(), library_epoch=client.epoch, writer_id=writer, asset_ids=ids))

    assert pin([aid]).status_code == 200
    assert post(client,"/deletions/originals",asset_id=aid,preview_token=token).status_code == 409
    assert pin([]).status_code == 200
    assert post(client,"/deletions/originals",asset_id=aid,preview_token=token).status_code == 200
    for _ in range(5):
        if not run_once(db):
            break
    assert client.get(f"/api/v1/assets/{aid}/download").status_code == 410


def test_same_name_retry(client):
    from hashlib import sha256
    note = post(client,"/notes").json()["data"]
    ids = []
    for index, body in enumerate((b"one",b"two",b"tri")):
        upload = post(client,"/uploads",note_id=note["id"],category="image",file_name="same.png",
                      expected_bytes=len(body)).json()["data"]["upload_id"]
        url = "/api/v1/uploads/"+upload
        params = dict(library_id=note["library_id"],library_epoch=client.epoch,note_id=note["id"])
        headers = {"x-library-epoch":client.epoch,"content-type":"application/octet-stream"}
        if index==1:
            assert client.put(url+"/body",content=b"x",headers=headers).status_code==422
            assert client.get(url,params=params).json()["data"]["state"]=="failed"
        assert client.put(url+"/body",content=body,headers=headers).status_code==200
        status = client.get(url,params=params).json()["data"]
        assert status["state"]=="received" and status["sha256"]==sha256(body).hexdigest()
        aid = post(client,"/uploads/"+upload+"/complete").json()["data"]["asset_id"]
        assert client.get(url,params=params).json()["data"]["asset_id"]==aid
        assert client.get(url,params=dict(params,note_id=uid())).status_code==404
        assert client.get("/api/v1/assets/"+aid+"/download").content==body
        ids.append(aid)
    assert len(set(ids))==3
