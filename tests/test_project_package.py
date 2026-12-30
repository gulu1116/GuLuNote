import base64
from app.worker.main import run_once
from api_client import post
from project_commands import send, view


def test_project_with_no_notes_still_has_a_downloadable_archive(client, db):
    project = send(client, "create", title="空项目")["id"]
    tid = post(client, "/exports", kind="project_zip", target_ids=[project]).json()["data"]["transfer_id"]
    assert run_once(db)
    result = client.get(f"/api/v1/transfers/{tid}/download")
    assert result.status_code == 200 and result.content.startswith(b"PK")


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


def test_copy_maps_new_members_links_and_events_and_rolls_back_a_late_error(client, db, tmp_path, sql_calls):
    from sqlalchemy import select
    from app.core.types import canonical, uid
    from app.infrastructure.schema import events
    from app.modules.tasks.schema import tasks, task_links
    from app.modules.transfer.archive import pack

    sources = [uid(), uid()]
    entries = [dict(source_id=k, path=f"{i}.md", title=f"源 {i}") for i, k in enumerate(sources)]
    original = [
        dict(id=uid(), title=f"  任务 {i}  ", description=f"备注 {i}", status=["Done", "Doing"][i % 2],
             revision=4, notes=sources[:i % 3]) for i in range(65)
    ]
    project = dict(id=uid(), library_id=uid(), revision=3, signature="copy", title="包",
                   description="内容", next_step="下一步", tasks=original, notes=sources)

    def copy():
        file = tmp_path / (uid() + ".zip")
        pack(file, {"0.md": b"first", "1.md": b"second", "project.json": canonical(project).encode()},
             dict(format="gulunote-export", notes=entries, project="project.json"))
        archive = base64.b64encode(file.read_bytes()).decode()
        preview = post(client, "/imports/prepare", archive_base64=archive).json()["data"]
        sql_calls.clear()
        return post(client, "/imports/" + preview["transfer_id"] + "/commit",
                    preview_token=preview["preview_token"], project_mode="copy")

    original[-1]["title"] = "  "
    failed = copy()
    assert failed.status_code == 422 and failed.json()["error"]["message"] == "任务标题不能为空"
    board = view(client)
    assert not (board["projects"] or board["notes"] or board["tasks"] or board["links"])
    original[-1]["title"] = "任务 64"
    copied = copy()
    assert copied.status_code == 200, copied.text
    assert not any("FROM project_links" in q for q in sql_calls)
    assert sum(q.startswith("INSERT INTO tasks ") for q in sql_calls) == 3
    assert sum(q.startswith("INSERT INTO project_links") for q in sql_calls) == 2
    data = copied.json()["data"]
    made, pid = data["imported"], data["project_id"]
    assert len(set(made)) == 2 and not set(made).intersection(sources)
    links = view(client)["links"]
    assert len(links) == 67 and all(e["owner_id"] == pid and e["role"] == "member" for e in links)
    assert {e["target_id"] for e in links if e["kind"] == "note"} == set(made)
    with db.engine.connect() as conn:
        rows = conn.execute(select(tasks)).mappings().all()
        assert len(rows) == 65 and {r["id"] for r in rows} == {e["target_id"] for e in links if e["kind"] == "task"}
        added = {t: d["added"] for t, d in conn.execute(
            select(events.c.entity_id, events.c.delta).where(events.c.entity_type == "task")
        )}
        pairs = set(conn.execute(select(task_links.c.task_id, task_links.c.note_id)).all())
        for row in rows:
            i = int(row["title"].split(" ")[1])
            assert row["title"] == f"任务 {i}" and row["description"] == f"备注 {i}"
            assert row["status"] == ["Todo", "Doing"][i % 2] and row["revision"] == 1
            assert added[row["id"]] == sorted(made[:i % 3])
            assert {n for t, n in pairs if t == row["id"]} == set(made[:i % 3])


def test_diagnostic_counts_only(client):
    n = post(client, "/notes", title="private title", markdown="secret text").json()["data"]
    result = client.get("/api/v1/maintenance/check")
    assert result.status_code == 200
    assert set(result.json()["data"]) == {"version", "counts"}
    assert not any(value in result.text for value in ("private", "secret", n["id"], "/home/"))
    assert all(isinstance(v, int) for v in result.json()["data"]["counts"].values())
