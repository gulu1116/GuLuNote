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


def test_lost_device_release_rescans_and_preserves_unknown(client, db):
    from sqlalchemy import delete, select
    from app.modules.assets.schema import refs
    from test_note_recovery import scope

    row = post(client, "/notes").json()["data"]
    nid = row["id"]
    url = "/api/v1/notes/"+nid+"/draft-assets"

    def attachment(owner):
        upload = post(client, "/uploads", note_id=owner, category="attachment",
                      file_name="offline.txt", expected_bytes=4).json()["data"]["upload_id"]
        assert client.put("/api/v1/uploads/"+upload+"/body", content=b"file",
                          headers={"x-library-epoch":client.epoch,
                                   "content-type":"application/octet-stream"}).status_code == 200
        aid = post(client, "/uploads/"+upload+"/complete").json()["data"]["asset_id"]
        assert post(client, "/notes/"+owner+"/assets/"+aid+"/detach",expected_revision="1").status_code == 200
        return aid

    first, second = attachment(nid), attachment(nid)
    other = attachment(post(client,"/notes").json()["data"]["id"])
    writer, d1, d2 = uid(), uid(), uid()

    def body(device, action="hold", **fields):
        return dict(scope(row), action=action, operation_id=uid(), device_id=device, writer_id=writer,
                    expected_revision=row["revision"], asset_ids=[], **fields)

    def send(payload):
        return client.put(url, json=payload)

    def preview(device):
        data = send(body(device,"preview_release")).json()["data"]
        assert {a["id"] for a in data["files"]} == {first, second}
        return body(device, "release", preview_token=data["preview_token"])

    assert send(dict(body(d1), library_epoch=uid())).status_code == 409
    assert send(dict(body(d1), asset_ids=[other])).status_code == 409
    assert send(body(d1)).json()["data"]["protected"] == 2
    assert send(body(d1)).status_code == 200
    assert post(client, "/deletion-previews/originals", asset_id=first).json()["data"]["protected"] == ["draft"]
    assert not post(client, "/deletion-previews/originals", asset_id=other).json()["data"]["protected"]
    stale = preview(d1)
    assert send(body(d2)).status_code == 200
    assert send(stale).status_code == 409
    cmd = preview(d1)
    assert send(dict(cmd, device_id=d2)).status_code == 409
    assert send(dict(cmd, writer_id=uid())).status_code == 409
    result = send(cmd).json()["data"]
    assert result["released"] == 2 and all(a["protected"] == ["draft"] for a in result["files"])
    assert send(cmd).json()["data"] == result
    assert send(dict(cmd,operation_id=uid())).status_code == 409
    with db.engine.begin() as conn:
        conn.execute(refs.insert().values(asset_id=first, ref_kind="unknown", ref_owner_id=uid()))
    result = send(preview(d2)).json()["data"]
    assert {a["id"]:a["protected"] for a in result["files"]} == {first:["unknown"],second:[]}
    preview_file = post(client, "/deletion-previews/originals", asset_id=first).json()["data"]
    assert post(client,"/deletions/originals",asset_id=first,preview_token=preview_file["preview_token"]).status_code == 409
    assert post(client,"/notes/"+nid+"/assets/"+first+"/detach",expected_revision="1").status_code == 409
    deletion = post(client,"/deletion-previews",target_type="note",target_id=nid).json()["data"]
    assert post(client,"/deletions",preview_token=deletion["preview_token"]).status_code == 409
    with db.engine.begin() as conn:
        assert conn.scalar(select(refs.c.ref_kind).where(refs.c.asset_id==first)) == "unknown"
        conn.execute(delete(refs).where(refs.c.asset_id==first,refs.c.ref_kind=="unknown"))
    from app.worker.main import run_once

    def schedule():
        token = post(client, "/deletion-previews/originals", asset_id=second).json()["data"]["preview_token"]
        return post(client,"/deletions/originals",asset_id=second,preview_token=token).json()["data"]["job_id"]

    def drain():
        for _ in range(15):
            if not run_once(db):
                break

    job = schedule()
    assert send(body(d1)).json()["data"]["protected"] == 2
    drain()
    assert client.get(f"/api/v1/assets/{second}/download").content == b"file"
    assert send(preview(d1)).status_code == 200
    assert schedule() != job
    drain()
    assert client.get(f"/api/v1/assets/{second}/download").status_code == 410
    assert client.get(f"/api/v1/assets/{other}/download").content == b"file"
