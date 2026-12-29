from hashlib import sha256
from io import BytesIO

from PIL import Image
from sqlalchemy import select

from app.core.types import uid
from app.modules.assets.schema import refs
from test_capture_records import API, command, data, scope


def upload_image(client, origin, cid, color, *, note_id=None):
    image = BytesIO()
    Image.new("RGB", (4, 4), color).save(image, "PNG")
    body = image.getvalue()
    owner = {**origin, "note_id": note_id} if note_id else {**origin, "capture_id": cid}
    operation = uid()
    upload = data(client.post(API + "/uploads", json={
        **owner, "operation_id": operation, "file_name": color + ".png", "category": "image",
        "declared_mime": "image/png", "expected_bytes": len(body)}))
    url = API + "/uploads/" + upload["upload_id"]
    data(client.put(url + "/body", content=body, headers={
        "content-type": "application/octet-stream", "x-library-epoch": origin["library_epoch"]}))
    result = data(client.post(url + "/complete", json={**origin, "operation_id": uid()}))
    cancel = {**owner, "operation_id": uid(), "upload_operation_id": operation,
              "asset_id": result["asset_id"], "sha256": sha256(body).hexdigest()}
    return url + "/cancel", cancel


def test_claim_selected_assets_only(client, db):
    origin = scope(client)
    command_body = command(origin)
    cid = command_body["capture_id"]
    _, first = upload_image(client, origin, cid, "red")
    _, second = upload_image(client, origin, cid, "blue")
    url = API + "/captures"
    body = {**command_body, "asset_ids": [second["asset_id"]]}
    for invalid in (
        {"capture_id": uid()}, {"library_id": uid()}, {"asset_ids": [uid()]},
        {"asset_ids": [second["asset_id"]] * 2},
    ):
        assert client.post(url, json={**body, **invalid}).status_code in (409, 422)
    result = data(client.post(url, json=body))
    assert data(client.post(url, json=body)) == result
    assert [a["id"] for a in data(client.get(url))["items"][0]["assets"]] == body["asset_ids"]
    with db.engine.connect() as conn:
        assert dict(conn.execute(select(refs.c.asset_id, refs.c.ref_kind)).all()) == {
            first["asset_id"]: "pending_insert", second["asset_id"]: "capture"}


def test_claim_multiple_images_is_atomic_and_queues_each_thumbnail_once(client, db):
    from app.infrastructure.schema import jobs

    origin = scope(client)
    body = command(origin)
    cid = body["capture_id"]
    ids = [upload_image(client, origin, cid, color)[1]["asset_id"] for color in ("red", "green", "blue")]
    url = API + "/captures"
    assert client.post(url, json={**body, "asset_ids": [*ids, uid()]}).status_code == 422
    with db.engine.connect() as conn:
        assert set(conn.execute(select(refs))) == {(aid, "pending_insert", cid) for aid in ids}
        assert not conn.scalar(select(jobs.c.id).where(jobs.c.type == "thumbnail"))
    body["asset_ids"] = ids[::-1]
    result = data(client.post(url, json=body))
    assert data(client.post(url, json=body)) == result
    with db.engine.connect() as conn:
        assert set(conn.execute(select(refs))) == {(aid, "capture", cid) for aid in ids}
        queued = conn.scalars(select(jobs.c.payload_json).where(jobs.c.type == "thumbnail"))
        assert sorted(payload["asset_id"] for payload in queued) == sorted(ids)


def test_ready_cancel_then_claim(client, db):
    origin = scope(client)
    body = command(origin)
    cid = body["capture_id"]
    url_a, a = upload_image(client, origin, cid, "red")
    url_b, b = upload_image(client, origin, cid, "blue")
    for invalid in ({"library_id": uid()}, {"capture_id": uid()}, {"upload_operation_id": uid()},
                    {"sha256": "0" * 64}, {"asset_id": b["asset_id"]}):
        assert client.post(url_a, json={**a, **invalid}).status_code in (403, 404, 409, 422)
    cancelled = data(client.post(url_a, json=a))
    assert cancelled == {"asset_id": a["asset_id"], "state": "finalized", "released": True}
    assert data(client.post(url_a, json=a)) == cancelled
    url = API + "/captures"
    assert client.post(url, json={**body, "asset_ids": [a["asset_id"]]}).status_code == 422
    payload = {**body, "asset_ids": [b["asset_id"]]}
    result = data(client.post(url, json=payload))
    assert data(client.post(url, json=payload)) == result
    assert client.post(url_b, json=b).status_code in (403, 404, 409, 422)
    records = data(client.get(url))["items"]
    assert len(records) == 1 and records[0]["id"] == cid
    assert [x["id"] for x in records[0]["assets"]] == payload["asset_ids"]
    with db.engine.connect() as conn:
        assert conn.execute(select(refs)).all() == [(b["asset_id"], "capture", cid)]
