from sqlalchemy import select
from app.core.types import iso
from .schema import assets, refs


def linked_note_asset(*conditions):
    linked = select(refs.c.asset_id).where(
        refs.c.ref_kind.in_(["explicit", "current", "pending_insert"]), *conditions
    )
    return (assets.c.state == "ready") & assets.c.id.in_(linked)


def public_assets(conn, query):
    rows = conn.execute(query.where(linked_note_asset())).mappings()
    result = []
    for row in rows:
        item = dict(row)
        item.pop("storage_key")
        item["created_at"] = iso(item["created_at"])
        result.append(item)
    return result
