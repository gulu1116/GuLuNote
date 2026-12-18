from hashlib import sha256
from app.core.types import uid
from app.supervisor.inventory import capture
from test_capture_records import API, data, scope, command, expected
from test_workspace import preview, batch, bootstrap


def test_capture_attachment_retry_and_permissions(client, db):
    origin = scope(client)
    item = command(origin, body="")
    content = b"image data"
    payload = dict(
        **origin,
        operation_id=uid(),
        capture_id=item["capture_id"],
        category="image",
        file_name="a.png",
        declared_mime="image/png",
        expected_bytes=len(content),
    )
    url = API + "/uploads"
    upload = data(client.post(url, json=payload))["upload_id"]
    assert data(client.post(url, json=payload))["upload_id"] == upload
    url += "/" + upload
    assert client.post(API + "/captures", json={**item, "asset_ids": [uid()]}).status_code == 422
    data(client.put(url + "/body", headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch}, content=content))
    params = dict(
        library_id=origin["library_id"], library_epoch=client.epoch, capture_id=item["capture_id"]
    )
    assert data(client.get(url, params=params))["sha256"] == sha256(content).hexdigest()
    complete = {**origin, "operation_id": uid()}
    aid = data(client.post(url + "/complete", json=complete))["asset_id"]
    assert data(client.post(url + "/complete", json=complete))["asset_id"] == aid
    download = API + "/assets/" + aid + "/download"
    assert client.get(download).status_code == 404
    item.update(asset_ids=[aid])
    row = data(client.post(API + "/captures", json=item))
    assert data(client.post(API + "/captures", json=item)) == row
    assert client.get(download).content == content
    with db.engine.connect() as conn:
        _, rows, files = capture(conn, db.asset_root)
        assert len(files) == len(rows["assets"]) == len(rows["captures"]) == 1
    data(client.post(API + "/captures/" + row["id"] + "/trash", json=expected(row)))
    assert client.get(download).status_code == 404
    assert client.post(API + "/captures", json=item).status_code == 404


def test_disable_reenable_does_not_restore_permission(client):
    old = scope(client)
    assert bootstrap(client)["capabilities"]["capture_enabled"]
    batch(client, preview(client, dict(period_enabled=False)))
    item = command(scope(client))
    result = data(client.post(API + "/captures", json=item))
    assert not result.get("note_id")
    batch(client, preview(client, dict(capture_enabled=False)))
    assert client.get(API + "/captures").status_code == 403
    assert client.post(API + "/captures", json=command(scope(client))).status_code == 403
    batch(client, preview(client, dict(capture_enabled=True, period_enabled=True)))
    assert client.post(API + "/captures", json=command(old)).status_code == 403
    assert not data(client.get(API + "/day-records/" + item["day_key"]))["note_id"]
    attach = API + "/captures/" + result["id"] + "/attach-day"
    current = data(client.get(API + "/captures"))["items"][0]
    payload = expected(current)
    attached = data(client.post(attach, json=payload))
    assert data(client.post(attach, json=payload)) == attached
    assert len(data(client.get(API + "/day-records/" + item["day_key"]))["items"]) == 1
