"""缩略图回归。整库恢复仅从离线入口传入已核验的 test 专库和两个独占空 schema。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.core.errors import Problem
from app.core.types import now
from app.infrastructure.db import Database
from app.infrastructure.schema import heads, jobs
from app.infrastructure.uow import Tx
from app.main import create_app
from app.modules.assets import service
from app.modules.assets.schema import assets
from app.supervisor.backup import backup, restore
from app.supervisor.cutover import preview, release
from app.worker.main import run_once
from app.worker.maintenance import collect
from test_acceptance_assets import upload
from test_notes import post


def upload_image(client, original):
    _, upload_id = upload(client, len(original))
    sent = client.put(
        f"/api/v1/uploads/{upload_id}/body", content=original,
        headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch},
    )
    assert sent.status_code == 200
    return post(client, f"/uploads/{upload_id}/complete").json()["data"]["asset_id"]


@pytest.mark.parametrize("change", ["swap", "missing", "changed", "same"])
def test_thumbnail_rechecks_original(client, db, change):
    def png(color):
        output = BytesIO()
        Image.new("RGB", (144, 72), color).save(output, "PNG", compress_level=0)
        return output.getvalue()

    original, other = png("#d08520"), png("#205ec0")
    assert len(original) == len(other) and original != other
    aid = upload_image(client, original)
    path = db.asset_root / aid / "original"
    saved = path.with_name("saved")
    url = f"/api/v1/assets/{aid}/"
    decode, publish = service.limited_run, service.publish

    def during_decode(*args, **kwargs):
        if change == "swap":
            # 在子进程读取期间原地覆盖同长异图，返回前还原路径及内容。
            path.write_bytes(other)
            try:
                return decode(*args, **kwargs)
            finally:
                path.write_bytes(original)
        result = decode(*args, **kwargs)
        if change in ("changed", "same"):
            path.rename(saved)
            path.write_bytes(other if change == "changed" else original)
        return result

    def before_publish(*args):
        if change == "missing":
            path.rename(saved)
        return publish(*args)

    try:
        with (
            patch.object(service, "limited_run", during_decode),
            patch.object(service, "publish", before_publish),
        ):
            assert run_once(db)
        if change == "missing":
            assert not path.exists()
        else:
            assert path.read_bytes() == (other if change == "changed" else original)
        _, (job,), asset = state(db)
        if change in ("missing", "changed"):
            assert job.state == "retry_wait" and job.result_json is None
            assert asset.thumbnail_status == "pending"
            assert client.get(url + "thumbnail").status_code == 404
            assert not (db.config.root / "thumbnails" / f"{aid}.png").exists()
    finally:
        if saved.exists():
            saved.replace(path)

    if change in ("missing", "changed"):
        with patch("app.worker.queue.now", return_value=now() + timedelta(seconds=5)):
            assert run_once(db)
    _, (done,), asset = state(db)
    assert done.id == job.id and done.state == "succeeded" and asset.thumbnail_status == "ready"
    assert done.attempt == (2 if change in ("missing", "changed") else 1)
    assert client.get(url + "download").content == original
    with Image.open(BytesIO(client.get(url + "thumbnail").content)) as thumb:
        assert thumb.getpixel((0, 0)) == (208, 133, 32)


def exercise_thumbnail_restore(db, schemas):
    data = BytesIO()
    Image.new("RGB", (1200, 600), "green").save(data, "PNG")
    original = data.getvalue()
    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.epoch = boot["library_epoch"]
        client.headers["x-csrf-token"] = boot["csrf_token"]
        aid = upload_image(client, original)
        url = f"/api/v1/assets/{aid}/"
        assert run_once(db)
        thumbnail = client.get(url + "thumbnail")
        assert thumbnail.status_code == 200
        client.app.state.db.engine.dispose()

    archive = db.config.root / "backups/portable.zip"
    backup(db, archive)
    (db.config.root / "thumbnails" / f"{aid}.png").unlink()
    report = preview(db, "restore", archive)
    restore(db, archive, report["confirmation"], report=report, candidate=schemas[0], trial=schemas[1])
    active = Database(db.config)
    try:
        with pytest.raises(Problem) as blocked:
            collect(active)
        assert blocked.value.status == 423
        release(active, active.gate.original["cutover"])
        check_rebuild(active, aid)
        with patch("app.modules.assets.service.limited_run", side_effect=OSError):
            assert run_once(active)
        failed = state(active)
        job, = [j for j in failed[1] if j.epoch == active.gate.original["epoch"]]
        assert job.state == "retry_wait" and job.attempt == 1
        assert failed[2].thumbnail_status == "pending"
        collect(active)
        assert state(active) == failed
        with patch("app.worker.queue.now", return_value=now() + timedelta(seconds=5)):
            assert run_once(active)
        retried = next(j for j in state(active)[1] if j.id == job.id)
        assert retried.state == "succeeded" and retried.attempt == 2
        with TestClient(create_app(db.config, management=True)) as client:
            client.get("/api/v1/bootstrap")
            assert client.get(url + "download").content == original
            assert client.get(url + "thumbnail").content == thumbnail.content
            client.app.state.db.engine.dispose()
        before = state(active)
        collect(active)
        assert state(active) == before and not run_once(active)
    finally:
        active.engine.dispose()


def state(db):
    with db.engine.connect() as conn:
        return (
            conn.execute(select(heads)).one(),
            conn.execute(select(jobs).order_by(jobs.c.id)).all(),
            conn.execute(select(assets)).one(),
        )


def check_rebuild(db, aid):
    pointer = db.gate.original
    initial = state(db)
    head, previous, asset = initial
    assert head.first_write_seq is None and head.write_seq == pointer["watermark"]
    assert asset.thumbnail_status == "pending" and asset.id == aid
    assert any(j.epoch != pointer["epoch"] and j.type == "thumbnail" and j.state == "succeeded"
               for j in previous)
    path = db.asset_root / asset.storage_key
    data = path.read_bytes()
    try:
        path.unlink()
        collect(db)
        path.write_bytes(b"x" * len(data))
        collect(db)
        assert state(db) == initial
    finally:
        path.write_bytes(data)

    flush = Tx.flush_head

    def interrupt(tx):
        flush(tx)
        assert tx.conn.scalar(select(jobs.c.id).where(jobs.c.epoch == tx.epoch))
        assert tx.conn.scalar(select(heads.c.first_write_seq)) == head.write_seq + 1
        raise RuntimeError("before commit")

    with patch.object(Tx, "flush_head", interrupt), pytest.raises(RuntimeError, match="before commit"):
        collect(db)
    assert state(db) == initial
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(collect, [db] * 8))
    after, rows, pending = state(db)
    assert pending == asset and after.write_seq == after.first_write_seq == head.write_seq + 1
    assert [j for j in rows if j.epoch != pointer["epoch"]] == previous
    job, = [j for j in rows if j.epoch == pointer["epoch"]]
    assert job.type == "thumbnail" and job.state == "pending" and job.payload_json["asset_id"] == aid
