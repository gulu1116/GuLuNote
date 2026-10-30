from sqlalchemy import select
from app.core.types import uid
from app.modules.ai import service
from app.modules.ai.schema import operations
from app.worker.main import run_once
from test_notes import post


def prepare(client, db, monkeypatch):
    note = post(client, "/notes", title="需要整理", markdown="必须保留正文").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    root = next(
        s["root_folder_id"]
        for s in client.get("/api/v1/sections").json()["data"]["items"]
        if s["code"] == "work"
    )
    target = post(client, "/folders", parent_id=root, name="整理目标").json()["data"]
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "总结",
            "keywords": [],
            "tag_suggestions": ["排查"],
            "folder_candidates": [{"folder_id": target["id"], "reason": "主题匹配"}],
        },
    )
    batch = post(
        client, "/ai/organization/batches", note_ids=[note["id"]], provider_id=provider["id"]
    ).json()["data"]
    assert run_once(db)
    current = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]
    result = current["items"][0]["result"]
    fields = {
        k: result["analysis"][k] for k in ["source_revision", "tree_revision", "content_hash"]
    }
    applied = post(
        client,
        f"/ai/analyses/{result['id']}/apply",
        folder_id=target["id"],
        tag_names=["排查"],
        **fields,
    ).json()["data"]
    return note, target, applied


def test_undo_preserves_later_content_and_other_added_tags(client, db, monkeypatch):
    note, target, applied = prepare(client, db, monkeypatch)
    current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    saved = client.put(
        f"/api/v1/notes/{note['id']}/content",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "writer_id": uid(),
            "client_seq": "1",
            "base_revision": current["revision"],
            "save_kind": "auto",
            "title": "新标题",
            "markdown": "之后编辑的正文",
        },
    )
    assert saved.status_code == 200
    manual = post(client, "/tags", name="手工标签").json()["data"]
    tags = client.get("/api/v1/tags").json()["data"]["items"]
    current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    added = client.put(
        f"/api/v1/notes/{note['id']}/tags",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": current["revision"],
            "tag_ids": [t["id"] for t in tags],
        },
    )
    assert manual["id"] and added.status_code == 200
    assert (
        post(client, f"/ai/organization/operations/{applied['operation_id']}/undo").status_code
        == 200
    )
    actual = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert actual["markdown"] == "之后编辑的正文" and actual["folder_id"] != current["folder_id"]
    assert actual["tags"] == ["手工标签"]
    with db.engine.connect() as conn:
        assert (
            conn.scalar(
                select(operations.c.state).where(operations.c.id == applied["operation_id"])
            )
            == "reverted"
        )


def test_undo_refuses_to_overwrite_later_move(client, db, monkeypatch):
    note, target, applied = prepare(client, db, monkeypatch)
    current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")
    other = post(client, "/folders", parent_id=root, name="用户之后的位置").json()["data"]
    post(
        client,
        f"/notes/{note['id']}/move",
        expected_revision=current["revision"],
        target_folder_id=other["id"],
    )
    response = post(client, f"/ai/organization/operations/{applied['operation_id']}/undo")
    assert response.status_code == 409 and response.json()["error"]["code"] == "UNDO_CONFLICT"
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["folder_id"] == other["id"]


def test_batch_is_recoverable_and_each_note_can_fail_independently(client, db):
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=str(i), markdown="资料").json()["data"] for i in range(2)]
    result = post(
        client,
        "/ai/organization/batches",
        note_ids=[n["id"] for n in notes],
        provider_id=provider["id"],
    ).json()["data"]
    post(client, f"/notes/{notes[0]['id']}/trash", expected_revision="1")
    while run_once(db):
        pass
    batch = client.get("/api/v1/ai/organization/batches/" + result["id"]).json()["data"]
    assert len(batch["items"]) == 2
    assert batch["items"][0]["result"]["state"] not in ["completed", "queued", "generating"]
    assert batch["items"][1]["result"]["state"] == "completed"


def test_undo_removes_only_untouched_empty_proposed_directories(client, db, monkeypatch):
    from app.modules.catalog.schema import folders

    note = post(client, "/notes", title="资料", markdown="正文").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")
    proposal = {"parent_id": root, "segments": ["自动建议目录", "子目录"], "reason": "分类建议"}
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "总结",
            "keywords": [],
            "folder_candidates": [],
            "new_folder_proposals": [proposal],
            "tag_suggestions": [],
        },
    )
    rid = post(
        client, "/ai/analyses", note_id=note["id"], source_revision="1", provider_id=provider["id"]
    ).json()["data"]["request_id"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + rid).json()["data"]
    payload = {
        k: result["analysis"][k] for k in ["source_revision", "tree_revision", "content_hash"]
    }
    operation = post(
        client, f"/ai/analyses/{rid}/apply", new_folder_proposal=proposal, **payload
    ).json()["data"]["operation_id"]
    assert post(client, f"/ai/organization/operations/{operation}/undo").status_code == 200
    with db.engine.connect() as conn:
        assert not conn.scalar(select(folders.c.id).where(folders.c.name == "自动建议目录"))
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"] == "正文"
