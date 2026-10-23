from app.core.types import uid
from app.worker.main import run_once


def post(c, path, **data):
    return c.post("/api/v1" + path, json={"operation_id": uid(), "library_epoch": c.epoch, **data})


def test_save_history_delete(client, db):
    c = client
    n = post(c, "/notes", title="原文", markdown="A\r\n  ").json()["data"]
    id = n["id"]
    writer = uid()

    def save(seq, body, manual=True, op=None):
        return c.put(
            "/api/v1/notes/" + id + "/content",
            json={
                "operation_id": op or uid(),
                "library_epoch": c.epoch,
                "writer_id": writer,
                "client_seq": str(seq),
                "base_revision": "1",
                "save_kind": "manual" if manual else "auto",
                "title": "原文",
                "markdown": body,
            },
        )

    op = uid()
    assert save(1, "A", op=op).status_code == 200
    assert save(1, "A", op=op).headers["x-operation-replayed"] == "true"
    assert save(1, "B", op=op).status_code == 409
    assert save(0, "old").status_code == 409
    assert save(2, "B").status_code == 200
    assert save(3, "A").status_code == 200
    assert len(c.get(f"/api/v1/notes/{id}/versions").json()["data"]["items"]) == 3
    assert save(4, "A").json()["data"]["snapshot_created"] is False
    assert save(5, "B", False).status_code == 200
    p = post(c, "/deletion-previews", target_type="note", target_id=id).json()["data"][
        "preview_token"
    ]
    assert save(6, "changed", False).status_code == 200
    assert post(c, "/deletions", preview_token=p).status_code == 409
    p = post(c, "/deletion-previews", target_type="note", target_id=id).json()["data"][
        "preview_token"
    ]
    assert post(c, "/deletions", preview_token=p).status_code == 200
    assert save(7, "resurrect").status_code == 410
    assert run_once(db)
    assert c.get("/api/v1/notes/" + id).status_code == 410


def test_tree_cycle_and_inbox(client):
    c = client
    roots = c.get("/api/v1/sections").json()["data"]["items"]
    root = roots[0]["root_folder_id"]
    a = post(c, "/folders", parent_id=root, name="A").json()["data"]["id"]
    b = post(c, "/folders", parent_id=a, name="B").json()["data"]["id"]
    assert post(c, "/folders", parent_id=root, name=" a ").status_code == 409
    tree = c.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    assert (
        post(
            c,
            f"/folders/{a}/move",
            target_parent_id=b,
            expected_revision="1",
            expected_tree_revision=tree,
        ).status_code
        == 409
    )
    id = post(c, "/notes").json()["data"]["id"]
    assert (
        c.put(
            "/api/v1/notes/" + id + "/favorite",
            json={
                "operation_id": uid(),
                "library_epoch": c.epoch,
                "expected_revision": "1",
                "value": True,
            },
        ).status_code
        == 422
    )
