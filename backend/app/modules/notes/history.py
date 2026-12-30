"""笔记快照、手动版本轮换与清理预览。恢复快照、未分类版本和仍在确认的内容不参与清理。"""

from itertools import groupby
from operator import itemgetter

from sqlalchemy import bindparam, delete, or_, select
from app.core.types import now, digest_items, uid
from app.core.errors import require
from app.modules import features
from app.modules.assets.references import add_refs
from app.modules.assets.schema import refs
from app.infrastructure.schema import settings
from app.worker.jobs import publish
from .document_parser import linked_assets
from .read import MANUAL_HISTORY, VERSION_ORDER
from .schema import notes, previews, versions


def manual(tx, n, flags, asset_ids):
    nid = n["id"]
    limit = flags["version_limit"] if flags else None
    # One extra row distinguishes an exactly full history from an existing backlog.
    bounded = type(limit) is int and 0 < limit <= 200
    rows = tx.conn.execute(MANUAL_HISTORY, {"lid": tx.lid, "nid": nid, "take": limit + 1 if bounded else 1}).all()
    if rows and rows[0].content_hash == n["content_hash"]:
        return None
    vid = snapshot(tx, n, tx.operation_id, "manual", asset_ids)
    if not bounded:
        rotate(tx, nid, limit if flags else features.setting(tx.conn, tx.library, "version_limit"))
    elif len(rows) == limit:
        # Both timestamps and the ID tie-breaker matter, especially with imported history.
        rotate(tx, nid, 1, candidates=(rows[-1].id, vid))
    return vid


def snapshot(tx, n, op, kind, asset_ids=None):
    vid = uid()
    tx.conn.execute(versions.insert().values(
        id=vid, note_id=n["id"], library_id=tx.lid, title=n["title"], markdown=n["markdown"],
        content_hash=n["content_hash"], operation_id=op, created_at=now(), kind=kind,
    ))
    if asset_ids is None:
        asset_ids = linked_assets(n["markdown"])
    add_refs(tx, "version", vid, asset_ids)
    return vid


def _inventory():
    lid = bindparam("lid")
    pending = select(previews.c.target_id).where(
        previews.c.library_id == lid, previews.c.epoch == bindparam("epoch"), previews.c.expires_at > bindparam("stamp"),
    )
    pins = refs.alias()
    pinned = select(refs.c.ref_owner_id).join(pins, pins.c.asset_id == refs.c.asset_id).where(
        refs.c.ref_kind == "version", pins.c.ref_kind.in_(["export", "draft", "pending_insert"]),
    )
    protected = or_(
        versions.c.kind != "manual", notes.c.state == "trashed",
        versions.c.note_id.in_(pending), versions.c.id.in_(pinned),
    )
    return select(
        versions.c.note_id, protected.label("protected"), versions.c.id, versions.c.kind,
        versions.c.content_hash, notes.c.revision, notes.c.state,
    ).join(notes, notes.c.id == versions.c.note_id).where(
        versions.c.library_id == lid, notes.c.library_id == lid,
    ).order_by(versions.c.note_id, *VERSION_ORDER)


_INVENTORY = _inventory()
_MANUAL = _INVENTORY.with_only_columns(versions.c.id, _INVENTORY.selected_columns.protected).where(
    versions.c.note_id == bindparam("nid"), versions.c.kind == "manual",
).limit(2)


def _scope(tx, **params):
    return dict(lid=tx.lid, epoch=tx.epoch, stamp=now(), **params)


def _version_plan(group, limit):
    protected, remove = [], []
    manual = 0

    def signed_versions():
        nonlocal manual
        for _, keep, vid, kind, content_hash, revision, state in group:
            if kind == "manual":
                manual += 1
            if keep:
                protected.append(vid)
            elif manual > limit:
                remove.append(vid)
            yield vid, kind, content_hash, revision, state

    dependency = digest_items(signed_versions())
    return dict(dependency=dependency, protected=protected, remove=remove, excess=max(0, manual - limit))


def plan(tx, limit, targets=None):
    query = _INVENTORY
    if targets is not None:
        query = query.where(versions.c.note_id.in_(targets))
    with tx.conn.execute(query.execution_options(yield_per=256), _scope(tx)) as rows:
        return {nid: _version_plan(group, limit) for nid, group in groupby(rows, key=itemgetter(0))}


def discard(tx, ids):
    if ids:
        tx.conn.execute(delete(refs).where(refs.c.ref_kind == "version", refs.c.ref_owner_id.in_(ids)))
        tx.conn.execute(delete(versions).where(
            versions.c.library_id == tx.lid, versions.c.kind == "manual", versions.c.id.in_(ids)
        ))


def rotate(tx, nid, limit, *, candidates=None):
    # 新增一版只允许正常轮换一版，不能顺带清掉未核对的积压。
    query = _MANUAL.offset(limit)
    if candidates is not None:
        query = query.where(versions.c.id.in_(candidates))
    excess = tx.conn.execute(query, _scope(tx, nid=nid)).all()
    if len(excess) == 1 and not excess[0].protected:
        discard(tx, [excess[0].id])


def prune(db, job):
    publish(db, job, lambda tx, _: execute(tx, job))


def execute(tx, job):
    data = job["payload_json"]
    row = tx.conn.execute(select(settings).where(
        settings.c.library_id == tx.lid, settings.c.key == "version_limit"
    )).mappings().first()
    revision = row["revision"] if row else 0
    limit = row["value_json"] if row else features.DEFAULTS["version_limit"]
    require(data.get("confirmed") and revision == data.get("revision")
            and limit == data.get("limit"),
            "PREVIEW_CHANGED", "Preview history again")
    current = plan(tx, limit, data["confirmed"].keys())
    require(current == data["confirmed"], "PREVIEW_CHANGED", "History changed, preview again")
    ids = [vid for item in current.values() for vid in item["remove"]]
    discard(tx, ids)
    return {"removed": ids}
