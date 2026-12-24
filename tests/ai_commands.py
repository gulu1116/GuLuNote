"""Exercise the feature and review steps through the same API used by the editor."""

from app.core.types import uid
from test_workspace import batch, bootstrap, preview


def enable(client, value=True):
    result = batch(client, preview(client, {"ai_enabled": value}))
    client.headers["X-Feature-Version"] = result["feature_state"]["version"]


def confirmed_post(client, route, **body):
    boot = bootstrap(client)
    body.update(operation_id=uid(), library_id=boot["library_id"], library_epoch=client.epoch,
                authorization_version=boot["authorization_version"])
    body.setdefault("expected_provider_revision", "1")
    response = client.post("/api/v1/ai/scope-preview", json=body)
    if response.status_code != 200:
        return response  # Invalid scopes and stale configurations fail during review.
    review = response.json()["data"]
    body.update(expires=review["expires"], confirmation=review["confirmation"])
    return client.post("/api/v1" + route, json=body)
