from app.core.types import uid
from app.modules.notes.document_parser import parse
from api_client import edit_scope as scope, post
from trash_commands import recycle
from asset_commands import start_image, upload


def test_complete_while_busy_keeps_staged_bytes_and_reserved_id(client, db):
    from sqlalchemy import select
    from app.modules.assets.schema import uploads
    from app.platform import locks

    _, upload_id = start_image(client)
    result = client.put(
        f"/api/v1/uploads/{upload_id}/body", content=b"picture",
        headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
    )
    assert result.status_code == 200
    with db.engine.connect() as conn:
        aid, temp, final = conn.execute(select(
            uploads.c.reserved_asset_id, uploads.c.temp_key, uploads.c.final_key,
        ).where(uploads.c.id == upload_id)).one()
    path = f"/uploads/{upload_id}/complete"
    with locks.try_exclusive(db.config.root / "runtime" / f"asset-{aid}.lock") as owned:
        assert owned
        busy = post(client, path)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "ASSET_BUSY"
        assert (db.config.root / temp).read_bytes() == b"picture"
        assert not (db.asset_root / final).exists()
    assert post(client, path).json()["data"]["asset_id"] == aid
    assert client.get(f"/api/v1/assets/{aid}/download").content == b"picture"


def test_upload_hash_replay_and_history(client, db, sql_calls):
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

    def check_lists(visible):
        sql_calls.clear()
        listed = c.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"]
        catalog = c.get("/api/v1/sync/catalog").json()["data"]["assets"]
        bundle = c.get("/api/v1/sync/note-bundles", params={"note_ids": nid}).json()["data"]
        assert all("assets.storage_key" not in sql for sql in sql_calls)
        assert catalog == bundle["assets"] == listed
        assert [item["id"] for item in listed] == ([aid] if visible else [])
        assert all("storage_key" not in item and isinstance(item["created_at"], str) for item in listed)
        assert c.get("/api/v1/sync/catalog?partial=true").json()["data"]["assets"] == []

    check_lists(True)  # 待插入
    candidates = f"/api/v1/deletion-previews/originals/{nid}"
    # 上传待用、正文引用和历史版本引用时都不能清理原件。
    assert not c.get(candidates).json()["data"]["items"]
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
    check_lists(True)  # 正文引用
    assert not c.get(candidates).json()["data"]["items"]
    assert save(2, "removed").status_code == 200
    check_lists(False)  # 仅历史版本引用
    assert not c.get(candidates).json()["data"]["items"]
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


def test_upload_rechecks_policy_and_detach_preserves_all_other_uses(client, db):
    from sqlalchemy import delete, select
    from sqlalchemy.dialects.mysql import insert

    from app.infrastructure.schema import settings
    from app.modules.assets.schema import refs

    note = post(client, "/notes", title="附件所有者", markdown="原文").json()["data"]
    nid = note["id"]
    scope = {k: note[k] for k in ("library_id", "authorization_version", "edit_token")}
    request = dict(scope, note_id=nid, category="attachment", writer_id=uid(),
                   file_name="clip.MP4", declared_mime="video/mp4", expected_bytes=4, operation_id=uid())
    first = post(client, "/uploads", **request).json()["data"]
    assert post(client, "/uploads", **request).json()["data"] == first
    path = "/uploads/" + first["upload_id"]
    assert client.put("/api/v1" + path + "/body", content=b"data", headers={
        "content-type": "application/octet-stream", "x-library-epoch": client.epoch,
    }).status_code == 200

    def policy(key, value):
        with db.engine.begin() as conn:
            conn.execute(insert(settings).values(
                library_id=note["library_id"], key=key, value_json=value, revision=1,
            ).on_duplicate_key_update(value_json=value, revision=settings.c.revision + 1))

    policy("attachment_max_bytes", 3)
    policy("video_extensions", [".webm"])
    result = post(client, path + "/complete")
    assert result.status_code == 422 and result.json()["error"]["code"] == "VIDEO_FORMAT_DISABLED"
    policy("video_extensions", [".mp4"])
    result = post(client, path + "/complete")
    assert result.status_code == 413 and result.json()["error"]["code"] == "ATTACHMENT_TOO_LARGE"
    policy("attachment_max_bytes", 4)
    aid = post(client, path + "/complete").json()["data"]["asset_id"]
    detach = f"/notes/{nid}/assets/{aid}/detach"

    def release():
        return post(client, detach, expected_revision=note["revision"])

    kinds = ("current", "pending_insert", "draft", "version", "export")
    with db.engine.begin() as conn:
        conn.execute(refs.insert(), [dict(asset_id=aid, ref_kind=k, ref_owner_id=nid) for k in kinds])
    for kind in kinds:
        error = release().json()["error"]
        assert error["code"] == "ASSET_IN_USE"
        assert error["message"] == (
            "请先从正文移除引用" if kind == "current" else "Draft, upload, history or export still needs the file"
        )
        with db.engine.begin() as conn:
            assert conn.scalar(select(refs.c.asset_id).where(refs.c.asset_id == aid, refs.c.ref_kind == "explicit"))
            conn.execute(delete(refs).where(refs.c.asset_id == aid, refs.c.ref_kind == kind))
    for _ in range(2):
        assert release().json()["data"] == {"detached": True, "history_retained": False}
    assert (db.asset_root / aid / "original").read_bytes() == b"data"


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
    items = client.get(f"/api/v1/deletion-previews/originals/{nid}").json()["data"]["items"]
    assert [a["id"] for a in items] == [aid]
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


def test_device_hold_uses_only_owned_ids_and_release_preserves_preview_order(client, db, sql_calls):
    from uuid import UUID, uuid5
    from sqlalchemy import select, update
    from app.core.types import digest
    from app.modules.assets.schema import assets, refs
    from app.modules.notes.schema import previews
    from api_client import data

    note = data(post(client, "/notes"))
    nid, lid = note["id"], note["library_id"]
    writer, device = uid(), uid()
    holder = str(uuid5(UUID(client.epoch), ":".join((lid, nid, device, writer))))
    path = "/api/v1/notes/" + nid + "/draft-assets"

    def send(action, ids=(), **fields):
        cmd = dict(scope(note), operation_id=uid(), device_id=device, writer_id=writer,
                   expected_revision=note["revision"], action=action, asset_ids=ids)
        return client.put(path, json={**cmd, **fields})

    assert data(send("hold")) == {"protected": 0}
    ids = [upload(client, nid, name=f"附件{i}.md") for i in range(4)]
    with db.engine.begin() as conn:
        conn.execute(update(assets).where(assets.c.id == ids[0]).values(state="delete_pending"))
        conn.execute(update(assets).where(assets.c.id == ids[1]).values(state="deleted"))
    for invalid in (ids[1], ids[2] + " ", uid()):
        assert send("hold", [invalid]).json()["error"]["code"] == "ASSET_NOT_READY"
    assert send("preview_release", [ids[1]]).json()["error"]["code"] == "ASSET_NOT_READY"
    assert send("preview_release", [ids[2]]).json()["error"]["code"] == "INVALID_INPUT"
    sql_calls.clear()
    assert data(send("hold")) == {"protected": 3}
    hold = list(sql_calls)
    assert data(send("hold", [ids[0], ids[0]])) == {"protected": 3}
    extra = upload(client, nid, name="后来上传.md")
    preview = data(send("preview_release"))
    with db.engine.connect() as conn:
        included = set(ids) - {ids[1]}
        rows = conn.execute(select(assets).where(
            assets.c.library_id == lid, assets.c.owner_note_id == nid,
            assets.c.state.in_(["ready", "delete_pending"]))).all()
        raw = [(a.id, a.sha256, a.state) for a in rows if a.id in included]
        links = sorted(tuple(r) for r in conn.execute(select(refs).where(refs.c.asset_id.in_(included))))
        assert {aid for aid, kind, owner in links if (kind, owner) == ("draft", holder)} == included
        signature = digest([lid, client.epoch, nid, holder, note["edit_token"], links, raw])
        assert conn.scalar(select(previews.c.dependency_hash).where(
            previews.c.id == preview["preview_token"])) == signature
    assert extra not in included
    assert [r["id"] for r in preview["files"]] == [aid for aid, _, _ in raw]
    sql_calls.clear()
    released = data(send("release", preview_token=preview["preview_token"]))
    assert released["released"] == 3
    assert [r["id"] for r in released["files"]] == [aid for aid, _, _ in raw]
    assert all("draft" not in r["protected"] for r in released["files"])
    assert not any("assets.original_name" in q for q in hold)
    assert sum(q.startswith("SELECT") and "FROM asset_refs" in q for q in sql_calls) == 1


def test_lost_device_release_rescans_and_preserves_unknown(client, db):
    from sqlalchemy import delete, select
    from app.modules.assets.schema import refs

    row = post(client, "/notes").json()["data"]
    nid = row["id"]
    url = "/api/v1/notes/"+nid+"/draft-assets"

    def attachment(owner):
        aid = upload(client, owner, b"file", "offline.txt")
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


def test_cancel_finalized_owner(client, db):
    from hashlib import sha256
    from sqlalchemy import select
    from app.modules.assets.schema import refs

    row = post(client, "/notes").json()["data"]
    nid = row["id"]
    scope = dict(library_id=row["library_id"], authorization_version=row["authorization_version"])
    content = b"same"
    digest = sha256(content).hexdigest()

    def upload(legacy=False):
        op, writer = uid(), uid()
        proof = {} if legacy else dict(writer_id=writer, edit_token=row["edit_token"])
        response = post(client, "/uploads", **scope, **proof, operation_id=op, note_id=nid,
                        category="image", file_name="same.png", expected_bytes=len(content))
        assert response.status_code == 200, response.text
        path = "/uploads/" + response.json()["data"]["upload_id"]
        assert client.put("/api/v1"+path+"/body", content=content, headers={
            "content-type": "application/octet-stream", "x-library-epoch": client.epoch}).status_code == 200
        aid = post(client, path+"/complete").json()["data"]["asset_id"]
        return path+"/cancel", dict(scope, upload_operation_id=op, writer_id=writer, note_id=nid,
                                    asset_id=aid, sha256=digest)

    def holds(aid):
        with db.engine.connect() as c:
            return set(c.scalars(select(refs.c.ref_kind).where(refs.c.asset_id == aid)))

    path, proof = upload()
    other_path, other = upload()
    old_path, old = upload(True)
    assert post(client, old_path, **old).status_code == 409
    assert holds(old["asset_id"]) == {"pending_insert"}
    aid = proof["asset_id"]
    assert post(client, path).json()["data"] == {"state": "finalized"}
    assert post(client, path, note_id=nid).status_code == 422
    for bad, expected in [(dict(upload_operation_id=uid()), "缺少原上传回执"),
                          (dict(writer_id=uid()), "请核对原上传及写入者")]:
        error = post(client, path, **{**proof, **bad}).json()["error"]
        assert error["code"] == "ASSET_IN_USE" and error["message"] == expected
    for mismatch in (dict(writer_id=other["writer_id"]), dict(upload_operation_id=uid()),
                     dict(upload_operation_id=other["upload_operation_id"]), dict(asset_id=other["asset_id"]),
                     dict(note_id=uid()), dict(sha256="0"*64), dict(library_id=uid()),
                     dict(library_epoch=uid()), dict(authorization_version="999")):
        assert post(client, path, **{**proof, **mismatch}).status_code in (403, 409)
        assert holds(aid) == {"pending_insert"}
    with db.engine.begin() as c:
        c.execute(refs.insert(), [dict(asset_id=aid, ref_owner_id=uid(), ref_kind=kind)
                                  for kind in ("draft", "unknown", "version")])
    op = uid()
    for _ in range(2):
        assert post(client, path, operation_id=op, **proof).json()["data"]["released"]
    assert not post(client, path, **proof).json()["data"]["released"]
    assert holds(aid) == {"draft", "unknown", "version"}
    assert client.get("/api/v1/assets/"+aid+"/download").content == content
    assert holds(other["asset_id"]) == {"pending_insert"}
    assert client.put("/api/v1/notes/"+nid+"/content", json=dict(
        scope, library_epoch=client.epoch, operation_id=uid(), edit_token=row["edit_token"],
        writer_id=other["writer_id"], client_seq="1", base_revision=row["revision"],
        base_content_hash=row["content_hash"], save_kind="manual", title="ok",
        markdown=f"![go](asset:{other['asset_id']})")).status_code == 200
    assert not post(client, other_path, **other).json()["data"]["released"]
    assert holds(other["asset_id"]) == {"current", "version"}


def test_cancel_insert_allows_reviewed_purge(client, db):
    row = post(client, "/notes").json()["data"]
    nid = row["id"]
    scope = dict(library_id=row["library_id"], authorization_version=row["authorization_version"])
    op, writer = uid(), uid()
    creation = dict(scope, operation_id=op, writer_id=writer, note_id=nid, category="image",
                    file_name="unplaced.png", expected_bytes=4)
    assert post(client, "/uploads", **creation).status_code == 409
    upload = post(client, "/uploads", **creation, edit_token=row["edit_token"]).json()["data"]["upload_id"]
    path = "/uploads/"+upload
    body = client.put("/api/v1"+path+"/body", content=b"data", headers={
        "content-type":"application/octet-stream", "x-library-epoch":client.epoch})
    aid = post(client, path+"/complete").json()["data"]["asset_id"]
    assert post(client, path+"/cancel", **scope, upload_operation_id=op, writer_id=writer,
                asset_id=aid, sha256=body.json()["data"]["sha256"], note_id=nid).json()["data"]["released"]
    assert post(client, f"/notes/{nid}/assets/{aid}/detach", expected_revision="1").status_code == 200
    assert (db.asset_root / aid / "original").read_bytes() == b"data"
    assert recycle(client, "note", nid, "1").status_code == 200
    review = post(client, "/trash/previews", target_type="note", target_id=nid).json()["data"]
    assert post(client, "/deletions", preview_token=review["preview_token"]).status_code == 200


def test_attachment_checks_follow_the_full_markdown_parser():
    from app.modules.notes.document_parser import linked_assets

    aid = uid()
    for body in [
        f"<asset:{aid}>",
        f"![图][id]\n\n[id]: <asset:{aid}>",
        f"[引用](a&#x73;set&#58;{aid})",
        f"[链接](asset\\:{aid})",
    ]:
        assert linked_assets(body) == parse(body).asset_ids == {aid}
    for body in [
        f"asset:{aid}",
        "[ ] 普通文本 [链接](https://site.invalid/)",
        f"`![图](asset:{aid})`",
        f"![图](asset:{aid}-invalid)",
    ]:
        assert linked_assets(body) == parse(body).asset_ids == set()


def test_draft_release_recovers_missing_current_and_version_links(client, db):
    from sqlalchemy import delete
    from app.core.types import content_hash
    from app.infrastructure.uow import locked_tx
    from app.modules.assets.schema import refs
    from app.modules.notes import service, read as note_read
    from app.modules.notes.schema import notes

    nid = post(client, "/notes", title="originals").json()["data"]["id"]
    path = "/api/v1/notes/" + nid
    first, second, other = (upload(client, nid) for _ in range(3))
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        note = note_read.get(conn, tx.lid, nid)
        note["markdown"] = f"[file](asset:{second})"
        note["content_hash"] = content_hash(note["title"], note["markdown"])
        service.snapshot_version(tx, note, uid(), "manual")
        body = f"![file](asset:{first})"
        conn.execute(notes.update().where(notes.c.id == nid).values(
            markdown=body, content_hash=content_hash(note["title"], body)
        ))
        conn.execute(delete(refs).where(refs.c.asset_id.in_([first, second, other])))

    row = client.get(path).json()["data"]
    writer, device = uid(), uid()

    def send(action, **extra):
        response = client.put(path + "/draft-assets", json=dict(
            scope(row), writer_id=writer, device_id=device, action=action, asset_ids=[],
            expected_revision=row["revision"], operation_id=uid(), **extra,
        ))
        assert response.is_success, response.text
        return response.json()["data"]

    assert send("hold")["protected"] == 3
    before = send("preview_release")
    assert {a["id"]: a["protected"] for a in before["files"]} == {
        first: ["current", "draft"], second: ["draft", "version"], other: ["draft"]
    }
    after = send("release", preview_token=before["preview_token"])
    assert {a["id"]: a["protected"] for a in after["files"]} == {
        first: ["current"], second: ["version"], other: []
    }
