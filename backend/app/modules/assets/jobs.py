"""Asset-keyed work. Reviewed manual removals use their separate preview key."""

from itertools import batched

from sqlalchemy import select

from app.core.errors import require
from app.infrastructure.schema import heads, jobs
from app.modules.catalog.queries import blocked_folders
from app.modules.notes.schema import notes
from app.worker.jobs import enqueue_many
from .schema import assets


def key(kind, aid):
    return kind + ":" + aid


def enqueue_assets(tx, kind, payloads):
    count = 0
    for batch in batched(payloads, 512):
        entries = ((row, key(kind, row["asset_id"])) for row in batch)
        count += len(enqueue_many(tx, kind, entries))
    return count


def pending_images(lid, epoch):
    blocked = blocked_folders(lid)
    scheduled = select(jobs.c.id).where(
        jobs.c.library_id == lid, jobs.c.epoch == epoch,
        jobs.c.dedupe_key == key("thumbnail", assets.c.id),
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


def thumbnail_source(conn, job):
    payload = job["payload_json"]
    aid = payload["asset_id"]
    row = conn.execute(
        select(
            assets.c.id, assets.c.owner_note_id, assets.c.capture_id, assets.c.storage_key,
            assets.c.sha256, assets.c.bytes, heads.c.authorization_version, jobs.c.payload_json,
        )
        .join(heads, heads.c.library_id == assets.c.library_id)
        .join(jobs, jobs.c.library_id == assets.c.library_id)
        .where(
            assets.c.id == aid, assets.c.library_id == job["library_id"],
            assets.c.state == "ready", assets.c.thumbnail_status == "pending",
            jobs.c.id == job["id"], jobs.c.epoch == job["epoch"], jobs.c.type == "thumbnail",
            jobs.c.dedupe_key == key("thumbnail", aid),
        )
    ).mappings().one_or_none()
    require(
        row and row["payload_json"] == payload
        and payload.get("sha256", row["sha256"]) == row["sha256"],
        "ASSET_CHANGED", "Recheck the image and thumbnail job",
    )
    return row
