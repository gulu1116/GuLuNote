"""Shared requests against the isolated test client and the three command proof shapes."""

from app.core.types import uid

API = "/api/v1"


def data(response):
    assert response.status_code < 300, response.text
    return response.json()["data"]


def get(client, path):
    res = client.get(path)
    assert res.status_code == 200, res.text
    return res.json()["data"]


def bootstrap(client):
    return get(client, API + "/bootstrap")


def post(c, path, **data):
    """POST takes a path relative to the API root and returns the raw response for error checks."""
    return c.post(API + path, json={"operation_id": uid(), "library_epoch": c.epoch, **data})


def edit_scope(row):
    return {k: row[k] for k in ("library_epoch", "library_id", "edit_token", "authorization_version")}


def expected(item):
    return dict(operation_id=uid(), expected_revision=item["revision"], **edit_scope(item))


def origin(row):
    return {
        "library_epoch": row["library_epoch"],
        "library_id": row["library_id"],
        "expected_revision": row["revision"],
        "edit_token": row["edit_token"],
    }


def command(row, **fields):
    """Preserve commands that carry a revision and edit token without the authorization version."""
    return dict(operation_id=uid(), **origin(row), **fields)
