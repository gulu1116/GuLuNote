"""手动版本按原 ID 预览。恢复快照、未分类版本和仍在确认的内容不参与清理。"""

from collections import defaultdict
from sqlalchemy import select, delete
from app.core.types import now, digest
from app.core.errors import require
from app.modules.assets.schema import refs
from app.infrastructure.schema import settings
from app.modules.features import DEFAULTS
from .schema import notes, previews, versions


def plan(tx, limit, targets=None):
    query = select(
        versions.c.note_id, versions.c.id, versions.c.kind, versions.c.content_hash,
        notes.c.revision, notes.c.state,
    ).join(notes, notes.c.id == versions.c.note_id).where(
        versions.c.library_id == tx.lid, notes.c.library_id == tx.lid,
    ).order_by(versions.c.note_id, versions.c.created_at.desc(), versions.c.id.desc())
    if targets is not None:
        query = query.where(versions.c.note_id.in_(targets))
    rows = defaultdict(list)
    for nid, *row in tx.conn.execute(query):
        rows[nid].append(row)
    pending = set(tx.conn.scalars(select(previews.c.target_id).where(
        previews.c.library_id == tx.lid, previews.c.epoch == tx.epoch,
        previews.c.expires_at > now(),
    )))
    pins = refs.alias()
    pinned = set(tx.conn.scalars(select(refs.c.ref_owner_id).join(
        pins, pins.c.asset_id == refs.c.asset_id
    ).join(versions, versions.c.id == refs.c.ref_owner_id).where(
        versions.c.library_id == tx.lid, refs.c.ref_kind == "version",
        pins.c.ref_kind.in_(["export", "draft", "pending_insert"]),
        versions.c.note_id.in_(rows),
    )))
    result = {}
    for nid, items in rows.items():
        manual = [vid for vid, kind, *_ in items if kind == "manual"]
        protected = [
            vid for vid, kind, _, _, state in items
            if kind != "manual" or state == "trashed" or nid in pending or vid in pinned
        ]
        result[nid] = dict(
            dependency=digest(items), protected=protected,
            remove=[v for v in manual[limit:] if v not in protected],
            excess=max(0, len(manual) - limit),
        )
    return result


def discard(tx, ids):
    from .service import version_hooks

    for vid in ids:
        for hook in version_hooks:
            hook(tx, None, vid)
    if ids:
        tx.conn.execute(delete(versions).where(
            versions.c.library_id == tx.lid, versions.c.kind == "manual", versions.c.id.in_(ids)
        ))


def rotate(tx, nid, limit):
    # 新增一版只允许正常轮换一版，不能顺带清掉未核对的积压。
    current = plan(tx, limit, [nid])[nid]
    if current["excess"] == 1:
        discard(tx, current["remove"])


def execute(tx, job):
    data = job["payload_json"]
    row = tx.conn.execute(select(settings).where(
        settings.c.library_id == tx.lid, settings.c.key == "version_limit"
    )).mappings().first()
    revision = row["revision"] if row else 0
    limit = row["value_json"] if row else DEFAULTS["version_limit"]
    require(data.get("confirmed") and revision == data.get("revision")
            and limit == data.get("limit"),
            "PREVIEW_CHANGED", "Preview history again")
    current = plan(tx, limit, data["confirmed"].keys())
    require(current == data["confirmed"], "PREVIEW_CHANGED", "History changed, preview again")
    ids = [vid for item in current.values() for vid in item["remove"]]
    discard(tx, ids)
    return {"removed": ids}
