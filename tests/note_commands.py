"""Notes, their linked tasks, resources and edits using the live revision."""

from app.core.types import uid
from api_client import get, post


def put(c, path, **fields):
    return c.put("/api/v1" + path, json={"operation_id": uid(), "library_epoch": c.epoch, **fields})


def edit(c, n, text, *, save_kind="auto"):
    current = get(c, "/api/v1/notes/" + n["id"])
    r = put(
        c,
        f"/notes/{n['id']}/content",
        writer_id=uid(),
        client_seq="1",
        base_revision=current["revision"],
        library_id=current["library_id"],
        edit_token=current["edit_token"],
        base_content_hash=current["content_hash"],
        save_kind=save_kind,
        title=current["title"],
        markdown=text,
    )
    assert r.status_code == 200, r.text


def original(client, nid):
    note = get(client, "/api/v1/notes/" + nid)
    return dict(
        expected_revision=note["revision"],
        edit_token=note["edit_token"],
        library_id=note["library_id"],
        authorization_version=note["authorization_version"],
    )


def linked_task(client):
    a, b = [post(client, "/notes", title=name, markdown="original").json()["data"]["id"] for name in "AB"]
    task = post(client, "/tasks", title="T", description="D", note_ids=[a, b]).json()["data"]
    return "/api/v1/notes/" + a, b, "/api/v1/tasks/" + task["id"]


def submit_resource(client, path, **fields):
    response = post(client, "/resources/" + path, **fields)
    assert response.status_code == 200, response.text
    return response.json()["data"]
