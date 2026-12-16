"""Conservative delayed cleanup. Losing the observation journal restarts the grace period."""

import json
import re
import time
from sqlalchemy import select, update
from app.infrastructure.runtime_gate import atomic_json
from app.infrastructure.uow import internal, locked_tx
from app.infrastructure.schema import jobs
from app.modules.assets.schema import assets, uploads
from app.modules.catalog.schema import closure, folders
from app.modules.notes.schema import notes
from app.modules.ai.schema import providers, requests
from app.modules.transfer.schema import transfers
from app.modules.transfer.service import release_pins
from app.worker.queue import TERMINAL, enqueue

GRACE = 86400
REBUILD_BATCH = 64


def _pending_images(lid, epoch):
    blocked = select(closure.c.descendant_id).join(
        folders, folders.c.id == closure.c.ancestor_id
    ).where(closure.c.library_id == lid, folders.c.state != "active")
    scheduled = select(jobs.c.id).where(
        jobs.c.library_id == lid, jobs.c.epoch == epoch,
        jobs.c.dedupe_key == "thumbnail:" + assets.c.id,
    ).exists()
    return (
        select(assets.c.id, assets.c.storage_key, assets.c.sha256)
        .join(notes, notes.c.id == assets.c.owner_note_id)
        .where(
            assets.c.library_id == lid, assets.c.state == "ready",
            assets.c.thumbnail_status == "pending", ~scheduled,
            notes.c.library_id == lid, notes.c.state == "active",
            notes.c.folder_id.not_in(blocked),
        )
    )


def _rebuild_thumbnails(db):
    from app.modules.assets.service import intact_original

    # 不在库头锁内读取原件。跳过缺失或损坏项，原件找回后下次再核。
    with db.engine.connect() as conn:
        lib = db.identity(conn)
        query = _pending_images(lib["id"], lib["epoch"])
        page = query
        checked = {}
        while rows := conn.execute(page.order_by(assets.c.id).limit(REBUILD_BATCH)).all():
            checked = {r.id: r for r in rows if intact_original(db.asset_root, r._mapping)}
            if checked or len(rows) < REBUILD_BATCH:
                break
            page = query.where(assets.c.id > rows[-1].id)
    if not checked:
        return

    # 锁内重新核对原件、可见性与本代任务。空轮询和并发落后者不推进首写。
    with db.gate.shared(), db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        changed = False
        for row in conn.execute(query.where(assets.c.id.in_(checked))):
            if checked[row.id] == row:
                payload = {"asset_id": row.id, "sha256": row.sha256}
                enqueue(tx, "thumbnail", payload, "thumbnail:" + row.id)
                changed = True
        if changed:
            tx.flush_head()


def collect(db, at=None):
    db.gate.check()
    if db.gate.original.get("cutover"):
        _rebuild_thumbnails(db)
        # 恢复后的旧依赖未经重新确认，不按旧观察记录删除。
        return
    at = time.time() if at is None else at
    journal = db.config.root / "runtime/cleanup-observations.json"
    try:
        observed = json.loads(journal.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        observed = {}
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]
    if observed.get("epoch") != epoch:
        observed = {"epoch": epoch}
    upload_since = observed.get("uploads", {})
    next_assets, next_uploads = {}, {}

    def action(tx):
        from app.modules.notes.retention import expire

        expire(tx, at)
        # Reconcile terminal export jobs, including lease expiry after a process crash.
        for tid, state in tx.conn.execute(
            select(transfers.c.id, jobs.c.state)
            .join(jobs, jobs.c.id == transfers.c.job_id)
            .where(
                transfers.c.library_id == tx.lid,
                transfers.c.epoch == tx.epoch,
                transfers.c.state == "pending",
                jobs.c.state.in_(TERMINAL),
            )
        ):
            release_pins(tx, tid)
            tx.conn.execute(update(transfers).where(transfers.c.id == tid).values(state=state))
        # 离线草稿可能尚未上报。原件仅按部署机逐项确认清理。
        for u in tx.conn.execute(
            select(uploads).where(
                uploads.c.library_id == tx.lid,
                uploads.c.epoch == tx.epoch,
                uploads.c.state.in_(["cancelled", "failed"]),
            )
        ).mappings():
            since = upload_since.get(u["id"], at)
            if u["state"] != "cancelled" and at - since < GRACE:
                next_uploads[u["id"]] = since
                continue
            if u["temp_key"]:
                file = (db.config.root / u["temp_key"]).resolve()
                if file.is_relative_to((db.config.root / "staging").resolve()):
                    file.unlink(missing_ok=True)
            tx.conn.execute(
                update(uploads).where(uploads.c.id == u["id"]).values(state="cancelled")
            )
        secret_refs = set(
            tx.conn.execute(
                select(providers.c.secret_ref).where(providers.c.secret_ref.is_not(None))
            ).scalars()
        )
        busy = tx.conn.scalar(
            select(requests.c.id).where(requests.c.state.in_(["queued", "generating"])).limit(1)
        )
        busy = busy or tx.conn.scalar(
            select(jobs.c.id)
            .where(
                jobs.c.type == "provider_test",
                jobs.c.state.in_(["pending", "running", "retry_wait"]),
            )
            .limit(1)
        )
        if not busy:
            for file in (db.config.root / "secrets").iterdir():
                if (
                    re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", file.name)
                    and file.name not in secret_refs
                    and file.is_file()
                    and at - file.stat().st_mtime >= GRACE
                ):
                    file.unlink()

    internal(db, epoch, action)
    atomic_json(journal, {"epoch": epoch, "assets": next_assets, "uploads": next_uploads})
