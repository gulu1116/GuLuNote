from sqlalchemy import select
from app.core.types import iso
from app.infrastructure.schema import row_dicts
from .schema import assets, refs


_PUBLIC_COLUMNS = tuple(col for col in assets.c if col is not assets.c.storage_key)


def linked_note_asset(*conditions):
    linked = select(refs.c.asset_id).where(
        refs.c.ref_kind.in_(["explicit", "current", "pending_insert"]), *conditions
    )
    return (assets.c.state == "ready") & assets.c.id.in_(linked)


def public_assets(conn, query):
    rows = conn.execute(query.with_only_columns(*_PUBLIC_COLUMNS).where(linked_note_asset()))
    result = list(row_dicts(rows))
    for item in result:
        item["created_at"] = iso(item["created_at"])
    return result
