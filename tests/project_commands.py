"""Project commands using either the last page proof or an explicit stale one."""

from app.core.types import uid
from api_client import edit_scope, get


def view(c):
    return get(c, "/api/v1/projects")


def send(c, action, *, proof=None, error=None, op=None, **payload):
    p = proof or view(c)["proof"]
    body = edit_scope(p)
    r = c.post(
        "/api/v1/projects",
        json=dict(
            **body,
            expected_revision=p["revision"],
            operation_id=op or uid(),
            action=action,
            **payload,
        ),
    )
    if error:
        assert r.status_code >= 400 and r.json()["error"]["code"] == error, r.text
        return
    assert r.status_code == 200, r.text
    return r.json()["data"]
