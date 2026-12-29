"""Review and apply versioned settings through the actual endpoints."""

from app.core.types import uid
from api_client import API, bootstrap, get


def preview(client, changes):
    boot = bootstrap(client)
    values = get(client, API + "/settings")
    body = {
        "operation_id": uid(), "library_epoch": client.epoch, "library_id": boot["library_id"],
        "authorization_version": boot["authorization_version"],
        "expected_revision": boot["capabilities"]["feature_state"]["revision"],
        "changes": [
            dict(key=k, value=v, expected_revision=values[k]["revision"]) for k, v in changes.items()
        ],
    }
    response = client.post(API + "/settings/preview", json=body)
    assert response.status_code == 200, response.text
    impact = response.json()["data"]
    return {**body, **{k: impact[k] for k in ("expires", "edit_token", "confirmed")}}


def batch(client, body, status=200):
    result = client.post(API + "/settings/batch", json=body)
    assert result.status_code == status, result.text
    return result.json()["data"] if status == 200 else result.json().get("data")


def configure(client, **changes):
    batch(client, preview(client, changes))
