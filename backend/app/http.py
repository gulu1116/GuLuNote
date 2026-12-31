"""Shared HTTP responses and receipt-aware writes for the authenticated API."""

import hashlib
import hmac
import secrets
import time

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.core.types import iso
from app.infrastructure import lan_scope
from app.infrastructure.schema import row_dicts
from app.infrastructure.uow import access
from app.operations import transact

SESSION_COOKIE = "gulunote_session"


def response(
    request, data, epoch=None, status=200, replayed=False, *, response_class=JSONResponse,
):
    return response_class(
        {
            "data": data,
            "meta": {
                "request_id": request.state.request_id,
                **({"library_epoch": epoch} if epoch else {}),
            },
        },
        status_code=status,
        headers={
            "X-Operation-Replayed": "true" if replayed else "false",
            "Cache-Control": "no-store",
        },
    )


def response_rows(rows, *, utc=(), **extra):
    """Encode each row once. Only the designated UTC fields use fixed microseconds and Z."""
    data = []
    for item in row_dicts(rows):
        for key, value in item.items():
            if key in utc:
                item[key] = iso(value)
            elif value is not None and not isinstance(value, (str, int, float)):
                item[key] = jsonable_encoder(value)
        item.update(extra)
        data.append(item)
    return data


def read_response(request, action, *, snapshot=False):
    """Read under the requested isolation, then release the connection before serialization."""
    with request.app.state.db.read_library(snapshot=snapshot) as (conn, library):
        data = action(conn, library)
    return response(request, data)


def read_snapshot(request, action):
    """Serialize the result and its epoch before maintenance may replace the library."""
    db = request.app.state.db
    with db.gate.shared(), db.read_library(snapshot=True) as (conn, library):
        return response(request, action(conn, library), library["epoch"])


def write_command(request, command, action, *, status=200, read_guard=None, legacy_route=None):
    # Middleware binds the actual method and path. Only older digests sometimes used a full URL path.
    route = legacy_route or access.get()[3]
    ack = transact(request.app.state.db, command, route, action, status=status, read_guard=read_guard)
    return response(request, ack.data, ack.epoch, ack.status, ack.replayed)


def session_token(request, lib, management, *, issue=False):
    secret = lan_scope.session_key(request.app.state.db.config.root)
    token = request.cookies.get(SESSION_COOKIE, "")
    if valid_session(token, secret, lib, management):
        return token
    if issue:
        raw = f"{int(time.time())}:{lib['id']}:{lib['epoch']}:{int(management)}:{secrets.token_hex(16)}"
        return raw + "." + _signature(secret, raw)


def _signature(secret, raw):
    return hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()


def valid_session(token, secret, lib, management):
    try:
        raw, signature = token.rsplit(".", 1)
        stamp, lid, epoch, scope, nonce = raw.split(":")
        return (
            (lid, epoch, scope) == (lib["id"], lib["epoch"], str(int(management)))
            and 0 <= time.time() - int(stamp) < 86400
            and hmac.compare_digest(signature, _signature(secret, raw))
        )
    except (ValueError, TypeError):
        return False
