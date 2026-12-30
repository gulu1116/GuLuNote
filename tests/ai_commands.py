"""Exercise the feature and review steps through the same API used by the editor."""

from app.core.types import uid
from api_client import bootstrap, post
from library_state import drain_automation
from settings_commands import batch, preview

API = "/api/v1/ai/"


def add_history(conn, rows):
    from sqlalchemy import select
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import requests

    template = conn.execute(select(jobs).where(jobs.c.id == rows[0]["job_id"])).mappings().one()
    owners = []
    for row in rows:
        row["job_id"] = uid()
        owners.append(dict(template, id=row["job_id"], dedupe_key=uid(), state="succeeded",
                           payload_json={"request_id": row["id"]}))
    conn.execute(jobs.insert(), owners)
    conn.execute(requests.insert(), rows)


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


def send(client, route, **body):
    result = confirmed_post(client, route, **body)
    assert result.status_code == 202, result.text
    return result.json()["data"]


def review(client, route="questions", **values):
    boot = bootstrap(client)
    body = dict(operation_id=uid(), library_epoch=client.epoch, library_id=boot["library_id"],
                authorization_version=boot["authorization_version"],
                expected_provider_revision="1", **values)
    result = client.post(API+"scope-preview", json=body)
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    return dict(body, confirmation=data["confirmation"], expires=data["expires"]), data["previews"][0]


def submit(client, body, route="questions"):
    result = client.post(API+route, json=body)
    assert result.status_code == 202, result.text
    return result.json()["data"]


def application(result):
    origin = result["apply_origin"]
    return dict(source_revision=origin["revision"], **{
        key: origin[key] for key in (
            "library_id", "authorization_version", "edit_token", "tree_revision", "content_hash"
        )
    })


def review_mock_automation(client, db):
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    check = post(client, f"/providers/{provider['id']}/test", expected_revision="1")
    assert check.status_code == 200
    drain_automation(db)
    state = batch(client, preview(client, {"automation_enabled": True}))["feature_state"]
    assert state["automation"]
    client.headers["X-Feature-Version"] = state["version"]
    return provider


def rule_setup(client, db, mode="suggest", limit=20):
    enable(client)
    roots = {
        s["code"]: s["root_folder_id"]
        for s in client.get("/api/v1/sections").json()["data"]["items"]
    }
    provider = review_mock_automation(client, db)
    values = dict(
        name="数据库整理",
        source_folder_id=roots["inbox"],
        provider_id=provider["id"],
        mode=mode,
        keywords=["MySQL"],
        enabled=True,
        daily_limit=limit,
        **(
            {"target_folder_id": roots["work"], "tag_names": ["数据库"]}
            if mode == "organize"
            else {}
        ),
    )
    rule = post(client, "/ai/organization/rules", **values).json()["data"]
    return rule, values, roots
