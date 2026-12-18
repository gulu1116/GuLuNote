from hashlib import sha256
from app.core.types import uid
from app.supervisor.inventory import capture
from test_capture_records import API, data, scope, command, expected
from test_workspace import preview, batch, bootstrap


def original_attachment(client, db):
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
    data(
        client.put(
            url + "/body",
            headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
            content=content,
        )
    )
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
    return row, item, download


def test_capture_attachment_retry_and_permissions(client, db):
    row, item, download = original_attachment(client, db)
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


def test_purge_day_keeps_capture_and_original(client, db, tmp_path):
    from app.supervisor.backup import backup
    from app.supervisor.inventory import read_package
    from app.worker.main import run_once
    from test_note_lifecycle import recycle, restore_group
    from test_notes import post

    row, item, download = original_attachment(client, db)
    nid = row["note_id"]
    other = data(client.post(API + "/captures", json=command(scope(client), days=2)))
    day = API + "/day-records/" + row["day_key"]
    version = data(client.get(day))["revision"]
    data(recycle(client, "note", nid, version))
    data(restore_group(client, "note", nid, str(int(version) + 1)))
    current = data(client.get(day))
    assert current["note_id"] == nid and current["items"][0]["id"] == row["id"]
    data(recycle(client, "note", nid, current["revision"]))
    p = data(post(client, "/trash/previews", target_type="note", target_id=nid))
    data(post(client, "/deletions", preview_token=p["preview_token"]))
    for _ in range(6):
        if not run_once(db):
            break
    archive = tmp_path / "after.zip"
    backup(db, archive)
    _, tables, files = read_package(archive)
    assert len(files) == 1 and len(tables["captures"]) == 2
    assert [r["note_id"] for r in tables["period_bindings"]] == [other["note_id"]]
    assert [r["note_id"] for r in tables["capture_entries"]] == [other["note_id"]]
    assert client.get(download).content == b"image data"
    item = data(client.get(API + "/captures"))["items"][0]
    assert item["id"] == row["id"] and item["projection_state"] == "pending"
    url = API + "/captures/" + item["id"] + "/attach-day"
    payload = expected(item)
    repaired = data(client.post(url, json=payload))
    assert data(client.post(url, json=payload)) == repaired
    assert repaired["note_id"] != nid and len(data(client.get(day))["items"]) == 1
