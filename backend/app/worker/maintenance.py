"""Conservative delayed cleanup. Losing the observation journal restarts the grace period."""

import json
import re
import time
from sqlalchemy import select, update
from app.infrastructure.runtime_gate import atomic_json
from app.infrastructure.uow import internal
from app.infrastructure.schema import jobs
from app.modules.assets.schema import assets, refs, uploads
from app.modules.ai.schema import providers, requests
from app.modules.transfer.schema import transfers
from app.modules.transfer.service import release_pins
from app.worker.queue import enqueue, TERMINAL

GRACE = 86400


def collect(db, at=None):
    db.gate.check()
    if db.gate.original.get("cutover"):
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
    asset_since, upload_since = observed.get("assets", {}), observed.get("uploads", {})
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
        # A pending image can still belong to an offline draft on another device.
        # Only saving its reference, explicitly detaching it, or deleting its owner
        # may release this protection; elapsed time cannot prove abandonment.
        protected = set(tx.conn.execute(select(refs.c.asset_id)).scalars())
        for a in tx.conn.execute(
            select(assets).where(assets.c.library_id == tx.lid, assets.c.state == "ready")
        ).mappings():
            if a["id"] in protected:
                continue
            since = asset_since.get(a["id"], at)
            if at - since < GRACE:
                next_assets[a["id"]] = since
                continue
            tx.conn.execute(
                update(assets).where(assets.c.id == a["id"]).values(state="delete_pending")
            )
            enqueue(tx, "asset_delete", {"asset_id": a["id"]}, "asset_delete:" + a["id"])
            tx.change("asset", a["id"], 0, "delete")
        for u in tx.conn.execute(
            select(uploads).where(
                uploads.c.library_id == tx.lid,
                uploads.c.epoch == tx.epoch,
                uploads.c.state != "finalized",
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
