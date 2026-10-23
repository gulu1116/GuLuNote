import base64
import hashlib
import hmac
import json
from app.core.types import canonical
from app.core.errors import require


def page(items, cursor, limit, binding, secret):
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
        except (ValueError, KeyError, TypeError):
            require(False, "INVALID_CURSOR", "游标无效", 422)
    more = offset + limit < len(items)
    token = None
    if more:
        raw = base64.urlsafe_b64encode(
            canonical({"offset": offset + limit, "binding": binding}).encode()
        ).decode()
        token = raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
    return {"items": items[offset : offset + limit], "next_cursor": token, "has_more": more}
