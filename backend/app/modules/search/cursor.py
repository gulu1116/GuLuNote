"""Bind a seek position to one library, query and search revision."""

import base64
from datetime import datetime
import hashlib
import hmac
import json

from app.core.errors import require
from app.core.types import canonical


def encode(secret, binding, row):
    payload = [binding, row["updated_at"], row["id"]]
    if "rank" in row:
        payload.insert(1, row["rank"])
    raw = base64.urlsafe_b64encode(canonical(payload).encode()).decode()
    return raw + "." + hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()


def decode(secret, binding, cursor):
    if not cursor:
        return None
    try:
        raw, sig = cursor.split(".")
        require(hmac.compare_digest(sig, hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()),
                "INVALID_CURSOR", "游标无效", 422)
        fields = json.loads(base64.urlsafe_b64decode(raw))
        if len(fields) == 3:
            fields.insert(1, None)
        previous, rank, stamp, nid = fields
        require(previous == binding, "SEARCH_CHANGED", "内容或筛选已变化，请重新查询")
        return rank, datetime.fromisoformat(stamp).replace(tzinfo=None), nid
    except (TypeError, ValueError):
        require(False, "INVALID_CURSOR", "游标无效", 422)
