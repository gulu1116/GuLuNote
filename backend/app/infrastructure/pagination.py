import base64
import hashlib
import hmac
import json
from app.core.types import canonical
from app.core.errors import require


def encode_cursor(secret, payload):
    raw = base64.urlsafe_b64encode(canonical(payload).encode()).decode()
    return raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()


def decode_cursor(secret, cursor):
    try:
        raw, sig = cursor.split(".")
        expected = hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
        require(hmac.compare_digest(sig, expected), "INVALID_CURSOR", "游标无效", 422)
        return json.loads(base64.urlsafe_b64decode(raw))
    except (ValueError, KeyError):
        require(False, "INVALID_CURSOR", "游标无效", 422)


def offset_for(cursor, limit, binding, secret):
    require(1 <= limit <= 100, "INVALID_INPUT", "每页数量应为1至100", 422)
    if not cursor:
        return 0
    try:
        state = decode_cursor(secret, cursor)
        require(state["binding"] == binding, "SEARCH_CHANGED", "列表或筛选条件已变化，请重新查询")
        offset = state["offset"]
        require(type(offset) is int and offset >= 0, "INVALID_CURSOR", "游标无效", 422)
        return offset
    except (KeyError, TypeError):
        require(False, "INVALID_CURSOR", "游标无效", 422)


def result_for(items, offset, limit, binding, secret):
    more = len(items) > limit
    token = None
    if more:
        token = encode_cursor(secret, {"offset": offset + limit, "binding": binding})
    return {"items": items[:limit], "next_cursor": token, "has_more": more}


def page(items, cursor, limit, binding, secret):
    offset = offset_for(cursor, limit, binding, secret)
    return result_for(items[offset : offset + limit + 1], offset, limit, binding, secret)


def query_page(conn, query, cursor, limit, binding, secret):
    """Read only this page from SQL while retaining signed, revision-bound cursors."""
    offset = offset_for(cursor, limit, binding, secret)
    rows = list(conn.execute(query.offset(offset).limit(limit + 1)).mappings())
    return result_for(rows, offset, limit, binding, secret)
