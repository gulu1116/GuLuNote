from hashlib import sha256

from sqlalchemy import select

from app.core.types import uid
from app.modules.assets.schema import refs
from api_client import API, data
from capture_commands import command, scope


def test_release_capture_pending(client, db, tmp_path):
    origin = scope(client)
    capture = command(origin)
    cid = capture["capture_id"]

    def stage(body):
        op = uid()
        session = data(
            client.post(
                API + "/uploads",
                json={
                    **origin,
                    "operation_id": op,
                    "capture_id": cid,
                    "file_name": "image.png",
                    "category": "image",
                    "declared_mime": "image/png",
                    "expected_bytes": len(body),
                },
            )
        )
        url = API + "/uploads/" + session["upload_id"]
        data(
            client.put(
                url + "/body",
                content=body,
                headers={
                    "content-type": "application/octet-stream",
                    "x-library-epoch": origin["library_epoch"],
                },
            )
        )
        aid = data(client.post(url + "/complete", json={**origin, "operation_id": uid()}))[
            "asset_id"
        ]
        return url + "/cancel", dict(
            **origin,
            operation_id=uid(),
            upload_operation_id=op,
            capture_id=cid,
            asset_id=aid,
            sha256=sha256(body).hexdigest(),
        )

    url, a = stage(b"a")
    other, b = stage(b"b")
    for bad in [
        dict(capture_id=uid()),
        dict(upload_operation_id=b["upload_operation_id"]),
        dict(asset_id=b["asset_id"]),
        dict(sha256=b["sha256"]),
        dict(library_id=uid()),
    ]:
        assert client.post(url, json={**a, **bad}).status_code >= 400
    released = data(client.post(url, json=a))
    assert released["released"] and data(client.post(url, json=a)) == released
    with db.engine.connect() as conn:
        assert not conn.scalar(select(refs.c.ref_kind).where(refs.c.asset_id == a["asset_id"]))
    capture["asset_ids"] = [b["asset_id"]]
    saved = data(client.post(API + "/captures", json=capture))
    assert data(client.post(API + "/captures", json=capture)) == saved
    assert client.post(other, json=b).status_code == 409
    for expected, item in [(404, a), (200, b)]:
        assert client.get(API + "/assets/" + item["asset_id"] + "/download").status_code == expected

    from app.supervisor.backup import backup
    from app.supervisor.inventory import read_package
    from app.worker.main import run_once

    archive = tmp_path / "detached.zip"
    backup(db, archive)
    _, tables, files = read_package(archive)
    assert len(files) == 2 and len(tables["captures"]) == 1
    for item in (a, b):
        args = dict(**origin, operation_id=uid(), asset_id=item["asset_id"])
        check = data(client.post(API + "/deletion-previews/originals", json=args))
        assert bool(check["protected"]) == (item is b)
        if item is a:
            data(
                client.post(
                    API + "/deletions/originals",
                    json={**args, "operation_id": uid(), "preview_token": check["preview_token"]},
                )
            )
    for _ in range(5):
        if not run_once(db):
            break
    archive = tmp_path / "after.zip"
    backup(db, archive)
    _, tables, files = read_package(archive)
    assert len(files) == 1
    assert {a["state"] for a in tables["assets"]} == {"ready", "deleted"}
