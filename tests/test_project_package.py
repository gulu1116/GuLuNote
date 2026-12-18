import base64
from app.worker.main import run_once
from test_projects import send, view
from test_notes import post


def test_portable_project_requires_explicit_copy_and_matching_revision(client, db):
    p = send(client, "create", title="季度回顾")["id"]
    send(client, "link", id=p, title="原件")
    n = post(client, "/notes", title="笔记", markdown="一段话").json()["data"]["id"]
    send(client, "link", id=p, kind="note", target_id=n)
    tid = post(client, "/exports", kind="project_zip", target_ids=[p]).json()["data"]["transfer_id"]
    for _ in range(12):
        if not run_once(db):
            break
    archive = client.get("/api/v1/transfers/" + tid + "/download")
    assert archive.status_code == 200

    def prepare():
        response = post(
            client, "/imports/prepare", archive_base64=base64.b64encode(archive.content).decode()
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def apply(preview, mode):
        return post(
            client,
            f"/imports/{preview['transfer_id']}/commit",
            preview_token=preview["preview_token"],
            project_mode=mode,
        )

    first = prepare()
    assert first["project"]["can_update"]
    assert apply(first, "notes").status_code == 200
    assert len(view(client)["projects"]) == 1
    check = prepare()
    send(client, "link", id=p, title="新的任务")
    assert apply(check, "update").status_code == 409
    copy = apply(prepare(), "copy")
    assert copy.status_code == 200, copy.text
    pid = copy.json()["data"]["project_id"]
    links = [i for i in view(client)["links"] if i["owner_id"] == pid]
    assert len(links) == 2 and pid != p
    assert all(i["target_id"] != n for i in links)


def test_diagnostic_counts_only(client):
    n = post(client, "/notes", title="private title", markdown="secret text").json()["data"]
    result = client.get("/api/v1/maintenance/check")
    assert result.status_code == 200
    assert set(result.json()["data"]) == {"version", "counts"}
    assert not any(value in result.text for value in ("private", "secret", n["id"], "/home/"))
    assert all(isinstance(v, int) for v in result.json()["data"]["counts"].values())
