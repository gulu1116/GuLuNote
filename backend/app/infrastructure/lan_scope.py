"""局域网每次开放使用独立范围，停开不恢复原会话和原编辑许可。"""

from contextvars import ContextVar
import hmac
import json
from app.core.errors import require
from .runtime_gate import session_secret

opening = ContextVar("lan_opening", default=None)


def current(root, *, ready_probe=False):
    try:
        state = json.loads((root / "runtime/lan-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if ready_probe and state.get("state") == "starting":
        return None
    scope = state.get("opening")
    require(
        state.get("state") == "running" and isinstance(scope, str) and scope,
        "LAN_DISABLED",
        "LAN access is disabled",
        403,
    )
    return scope


def scoped(key, scope):
    if scope is None:
        return key
    return hmac.digest(key, ("gulunote/lan/v1/" + scope).encode(), "sha256")


def session_key(root):
    return scoped(session_secret(root), opening.get())
