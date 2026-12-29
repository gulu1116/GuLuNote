"""Exercise real, completed uploads with small in-memory originals."""

import base64

from app.modules.transfer.archive import pack
from api_client import post


def start_image(client, size=7):
    note = post(client, "/notes").json()["data"]["id"]
    result = post(
        client,
        "/uploads",
        note_id=note,
        category="image",
        file_name="sample.img",
        expected_bytes=size,
    ).json()["data"]
    return note, result["upload_id"]


def complete(client, upload_id, body):
    response = client.put(
        f"/api/v1/uploads/{upload_id}/body", content=body,
        headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
    )
    assert response.status_code == 200, response.text
    return post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]


def upload_image(client, original):
    _, upload_id = start_image(client, len(original))
    return complete(client, upload_id, original)


def upload(client, note_id, body=b"data", name="a.txt", **metadata):
    session = post(
        client, "/uploads", note_id=note_id, category="attachment", file_name=name,
        expected_bytes=len(body), **metadata,
    ).json()["data"]
    return complete(client, session["upload_id"], body)


def portable(tmp_path, entries, files):
    path = tmp_path / "portable.zip"
    pack(path, files, {"format": "gulunote-export", "notes": entries})
    return base64.b64encode(path.read_bytes()).decode()
