import base64
import hashlib
import hmac
import json
from app.core.types import canonical
from app.core.errors import require


def offset_for(cursor, limit, binding, secret):
    require(1 <= limit <= 100, "INVALID_INPUT", "每页数量应为1至100", 422)
    offset = 0
    if cursor:
        try:
            raw, sig = cursor.split(".")
            require(
                hmac.compare_digest(
                    sig, hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
                ),
                "INVALID_CURSOR",
                "游标无效",
                422,
            )
            state = json.loads(base64.urlsafe_b64decode(raw))
            require(
                state["binding"] == binding, "SEARCH_CHANGED", "列表或筛选条件已变化，请重新查询"
            )
            offset = state["offset"]
            require(type(offset) is int and offset >= 0, "INVALID_CURSOR", "游标无效", 422)
        except (ValueError, KeyError, TypeError):
            require(False, "INVALID_CURSOR", "游标无效", 422)
    return offset


def result_for(items, offset, limit, binding, secret):
    more = len(items) > limit
    token = None
    if more:
        raw = base64.urlsafe_b64encode(
            canonical({"offset": offset + limit, "binding": binding}).encode()
        ).decode()
        token = raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
    return {"items": items[:limit], "next_cursor": token, "has_more": more}


def page(items, cursor, limit, binding, secret):
    offset = offset_for(cursor, limit, binding, secret)
    return result_for(items[offset : offset + limit + 1], offset, limit, binding, secret)


def query_page(conn, query, cursor, limit, binding, secret):
    """Read only this page from SQL while retaining signed, revision-bound cursors."""
    offset = offset_for(cursor, limit, binding, secret)
    rows = list(conn.execute(query.offset(offset).limit(limit + 1)).mappings())
    return result_for(rows, offset, limit, binding, secret)
