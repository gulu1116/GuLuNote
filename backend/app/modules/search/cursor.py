"""Bind a seek position to one library, query and search revision."""

from datetime import datetime

from app.core.errors import require
from app.infrastructure.pagination import decode_cursor, encode_cursor


def encode(secret, binding, row):
    payload = [binding, row["updated_at"], row["id"]]
    if "rank" in row:
        payload.insert(1, row["rank"])
    return encode_cursor(secret, payload)


def decode(secret, binding, cursor):
    if not cursor:
        return None
    try:
        fields = decode_cursor(secret, cursor)
        if len(fields) == 3:
            fields.insert(1, None)
        previous, rank, stamp, nid = fields
        require(previous == binding, "SEARCH_CHANGED", "内容或筛选已变化，请重新查询")
        return rank, datetime.fromisoformat(stamp).replace(tzinfo=None), nid
    except (TypeError, ValueError):
        require(False, "INVALID_CURSOR", "游标无效", 422)
