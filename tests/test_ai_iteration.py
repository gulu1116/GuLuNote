import json

from app.modules.ai import service
from app.modules.ai.analysis_context import split_document
from app.worker.main import run_once
from test_notes import post
from ai_commands import confirmed_post, enable
from test_organization import application


def setup_analysis(client, text="正文"):
    note = post(client, "/notes", title="分析测试", markdown=text).json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    fields = dict(note_id=note["id"], source_revision=note["revision"], provider_id=provider["id"])
    return note, fields


def test_analysis_recovery_and_deduplication(client, db):
    enable(client)
    note, fields = setup_analysis(client)
    first = confirmed_post(client, "/ai/analyses", **fields).json()["data"]
    duplicate = confirmed_post(client, "/ai/analyses", **fields).json()["data"]
    assert duplicate["request_id"] == first["request_id"] and duplicate["reused"]
    state = client.get(f"/api/v1/notes/{note['id']}/ai-state").json()["data"]
    assert state["active"]["id"] == first["request_id"] and state["latest_success"] is None
    assert run_once(db)
    state = client.get(f"/api/v1/notes/{note['id']}/ai-state").json()["data"]
    assert state["active"] is None and state["latest_success"]["id"] == first["request_id"]
    job = next(
        j for j in client.get("/api/v1/jobs").json()["data"]["items"] if j["id"] == first["job_id"]
    )
    assert job["result_url"] == f"/notes/{note['id']}?analysis=1"


def test_empty_apply_preserves_result_and_tree_edit_requires_fresh_review(client, db):
    enable(client)
    note, fields = setup_analysis(client)
    request = confirmed_post(client, "/ai/analyses", **fields).json()["data"]
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")
    assert run_once(db)
    result = client.get(f"/api/v1/ai/requests/{request['request_id']}").json()["data"]
    payload = application(result)
    assert post(client, f"/ai/analyses/{result['id']}/apply", **payload).status_code == 422
    post(client, "/folders", parent_id=root, name="无关目录")
    stale = post(client, f"/ai/analyses/{result['id']}/apply", tag_names=["模拟"], **payload)
    assert stale.status_code == 409
    request = confirmed_post(client, "/ai/analyses", **fields).json()["data"]
    assert run_once(db)
    result = client.get(f"/api/v1/ai/requests/{request['request_id']}").json()["data"]
    payload = application(result)
    assert (
        post(
            client, f"/ai/analyses/{result['id']}/apply", tag_names=["模拟"], **payload
        ).status_code
        == 200
    )
    actual = client.get(f"/api/v1/notes/{note['id']}").json()["data"]
    assert actual["markdown"] == "正文" and actual["tags"] == ["模拟"]
    assert (
        post(
            client, f"/ai/analyses/{result['id']}/apply", tag_names=["模拟"], **payload
        ).status_code
        == 409
    )


def test_analysis_covers_document_tail_and_reports_partial_budget(client, db, monkeypatch):
    enable(client)
    original = "开始\n\n" + ("一段正文\n\n" * 4500) + "最终结论：必须保留。"
    note, fields = setup_analysis(client, original)
    seen = []

    def invoke(p, secret, messages, kind):
        seen.append(json.loads(messages[-1]["content"]))
        return {"summary": "结论", "keywords": [], "tag_suggestions": [], "folder_candidates": []}

    monkeypatch.setattr(service, "invoke", invoke)
    rid = confirmed_post(client, "/ai/analyses", **fields).json()["data"]["request_id"]
    assert run_once(db)
    result = client.get(f"/api/v1/ai/requests/{rid}").json()["data"]
    assert result["state"] == "completed"
    excerpts = [s["evidence"][0]["excerpt"] for s in seen if "evidence" in s]
    assert "".join(excerpts) == original
    assert result["result_json"]["coverage"]["complete"]
    assert client.get(f"/api/v1/notes/{note['id']}").json()["data"]["markdown"] == original
    parts, covered = split_document("x" * 300000)
    assert len(parts) == 24 and covered == 288000


def test_directory_candidates_are_ranked_across_large_tree(client, db):
    from app.infrastructure.uow import internal
    from app.modules.catalog.service import create
    from app.modules.ai.analysis_context import directory_context
    from app.modules.notes.service import get

    note, fields = setup_analysis(client, "MySQL 连接池排查")
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")

    def prepare(tx):
        for i in range(105):
            create(tx, root, f"其他资料{i}")
        target = create(tx, root, "MySQL 连接池")
        context = directory_context(tx, get(tx.conn, tx.lid, note["id"]))
        return target, context

    target, context = internal(db, client.epoch, prepare)
    assert len(context) == 100
    assert any(f["folder_id"] == target["id"] and f["path"][-1] == "MySQL 连接池" for f in context)
