"""原件下载。每次请求前固定专库的登记和文件样本。"""

from hashlib import sha256
import os
from unittest.mock import patch

import pytest

from app.core.types import now, uid
from app.modules.assets import routes
from app.modules.assets.schema import assets
from test_note_lifecycle import recycle
from test_notes import post
from test_p01_thumbnails import upload_image
from test_trash_restore_auth import snapshot


@pytest.mark.parametrize("change", ["missing", "short", "long", "digest"])
def test_verify_whole_original_before_download(client, db, change):
    note = post(client, "/notes").json()["data"]
    original = b"0123456789" * 8000
    sample = {
        "missing": None, "short": original[:-1], "long": original + b"x",
        "digest": original[:-1] + b"x",
    }[change]
    aid = uid()
    key = aid + "/original"
    with db.engine.begin() as conn:
        conn.execute(assets.insert().values(
            id=aid, library_id=note["library_id"], owner_note_id=note["id"],
            storage_key=key, original_name="sample.bin", mime="application/octet-stream",
            bytes=len(original), sha256=sha256(original).hexdigest(), state="ready",
            thumbnail_status="unsupported", created_at=now(),
        ))
    path = db.asset_root / key
    path.parent.mkdir()
    if sample is not None:
        path.write_bytes(sample)
    before = snapshot(db)
    url = f"/api/v1/assets/{aid}/download"
    partial = {"Range": "bytes=1-8"}

    def download(headers):
        with patch.object(routes, "_copy_download", wraps=routes._copy_download) as copy:
            response = client.get(url, headers=headers)
        assert copy.call_count == 1 and copy.call_args.args[2].closed
        assert snapshot(db) == before
        return response

    for headers in ({}, partial):
        response = download(headers)
        assert response.status_code == 503
        error = response.json()["error"]
        assert error["code"] == "STORAGE_UNAVAILABLE" and error["retryable"]
        assert "content-disposition" not in response.headers
        assert (path.read_bytes() if path.exists() else None) == sample

    path.write_bytes(original)
    full = download({})
    assert full.status_code == 200 and full.content == original
    assert full.headers["content-disposition"] == 'attachment; filename="sample.bin"'
    assert full.headers["content-type"] == "application/octet-stream"
    part = download({**partial, "If-Range": full.headers["etag"]})
    assert part.status_code == 206 and part.content == original[1:9]
    assert part.headers["content-range"] == f"bytes 1-8/{len(original)}"
    assert path.read_bytes() == original


def test_download_checks_owner_before_opening_original(client, db):
    aid = upload_image(client, b"picture")
    owner = snapshot(db)["assets"][0].owner_note_id
    assert recycle(client, "note", owner, "1").status_code == 200
    before = snapshot(db)
    with patch.object(routes, "_copy_download") as copy:
        refused = client.get(f"/api/v1/assets/{aid}/download", headers={"Range": "bytes=0-1"})
        assert refused.status_code == 410 and refused.json()["error"]["code"] == "NOTE_DELETED"
        copy.assert_not_called()
    assert snapshot(db) == before


def test_download_rechecks_current_path_after_copy(client, db):
    original = b"same bytes"
    aid = upload_image(client, original)
    path = db.asset_root / aid / "original"
    url = f"/api/v1/assets/{aid}/download"
    # 改元数据后仍是原件。换成同内容、同长度、同修改时间的新文件则必须拒绝。
    os.utime(path, (1700000000, 1700000000))
    assert client.get(url).content == original
    verify = routes.service._verify_original

    def replace_after_copy(*args):
        stamp = verify(*args)
        other = path.with_name("replacement")
        other.write_bytes(original)
        os.utime(other, (1700000000, 1700000000))
        other.replace(path)
        return stamp

    with patch.object(routes.service, "_verify_original", replace_after_copy):
        refused = client.get(url)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert "content-disposition" not in refused.headers
