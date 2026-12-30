import json

from app.modules.ai import service
from api_client import post
from settings_commands import batch, preview
from ai_commands import confirmed_post, enable, review, submit
from library_state import drain
from project_commands import send as project

API = "/api/v1/ai/"


def prepare(client):
    enable(client)
    provider = post(client, "/providers", display_name="本地测试", kind="mock").json()["data"]
    pid = project(client, "create", title="春季发布", next_step="核对封面")["id"]
    project(client, "link", id=pid, title="未勾选的成员")
    task = post(client, "/tasks", title="修订", description="核对正文").json()["data"]
    note = post(client, "/notes", title="版式", markdown="核对段落").json()["data"]
    return dict(provider_id=provider["id"], question="对比进度"), pid, task["id"], note["id"]


def test_material_search_is_local_and_scoped(client, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "invoke", lambda *_: calls.append(1))
    assert client.get(API + "materials").status_code == 403
    _, pid, tid, nid = prepare(client)
    hits = client.get(API + "materials", params={"q": "核对"}).json()["data"]["items"]
    assert {(h["kind"], h["id"]) for h in hits} == {("note", nid), ("task", tid), ("project", pid)}
    assert not client.get(API + "materials", params={"q": "%"}).json()["data"]["items"]
    selected = client.get(API + "materials", params={"ids": [tid, pid]}).json()["data"]["items"]
    assert {h["id"] for h in selected} == {tid, pid}
    assert not calls


def test_preview_only_reads_task_and_project_fields_needed_by_the_requested_scope(client, sql_calls):
    data, pid, tid, _ = prepare(client)
    exact = dict(kind="selected_objects", project_ids=[pid], task_ids=[tid], include_tasks=True)
    for scope in (exact, dict(kind="all", include_global=True)):
        sql_calls.clear()
        review(client, scope=scope, **data)
        task_reads = [q for q in sql_calls if "FROM tasks " in q and "tasks.description" in q]
        project_reads = [q for q in sql_calls if "FROM projects " in q and "projects.description" in q]
        assert len(task_reads) == len(project_reads) == 1
        assert "tasks.remark" not in task_reads[0] and "tasks.next_step" not in task_reads[0]
        assert "projects.origin" not in project_reads[0]
        assert ("projects.milestones" in project_reads[0]) == bool(scope.get("include_global"))


def test_exact_sources_do_not_follow_links_or_include_other_notes(client, db, monkeypatch):
    data, pid, tid, nid = prepare(client)
    calls = []

    def model(_config, _secret, messages, _kind):
        calls.append(json.loads(messages[-1]["content"]))
        return {"answer": "已核对", "citations": [e["evidence_id"] for e in calls[-1]["evidence"]]}

    monkeypatch.setattr(service, "invoke", model)
    selected = dict(kind="selected_objects", project_ids=[pid], task_ids=[tid], include_tasks=True)
    body, view = review(client, scope=selected, **data)
    assert view["context"]["notes_read"] == 0
    assert {e["source_id"] for e in view["sources"]} == {pid, tid}
    assert "未勾选的成员" not in json.dumps(view, ensure_ascii=False)
    changed = dict(body, scope=dict(selected, note_ids=[nid]))
    assert client.post(API + "questions", json=changed).status_code == 409
    ack = submit(client, body)
    drain(db)
    assert len(calls) == 1
    sent = calls[0]["evidence"]
    assert [(e["evidence_id"], e["title"], e["excerpt"]) for e in sent] == [
        (e["evidence_id"], e["title"], e["excerpt"]) for e in view["sources"]
    ]
    assert all("source_id" not in e and "content_hash" not in e for e in sent)
    assert "核对段落" not in json.dumps(calls, ensure_ascii=False)
    path = "/ai/requests/" + ack["request_id"]
    answer = client.get("/api/v1" + path).json()["data"]
    assert all(e["state"] == "active" for e in answer["evidence"])
    saved = post(client, path + "/actions", kind="note", title="整理结果").json()["data"]
    markdown = client.get("/api/v1/notes/" + saved["id"]).json()["data"]["markdown"]
    assert f"/projects/{pid}" in markdown and f"/planner?task={tid}" in markdown
    assert "note:None" not in markdown
    mixed = dict(selected, note_ids=[nid])
    resp = confirmed_post(
        client, "/ai/questions", scope=mixed, session_id=ack["session_id"], **data
    )
    assert resp.status_code == 409
    _, mixed_view = review(client, scope=mixed, **data)
    assert {s["source_kind"] for s in mixed_view["sources"]} == {"note", "task", "project"}


def test_project_revision_is_fenced_at_preview_dispatch_and_save(client, db, monkeypatch):
    data, pid, tid, _ = prepare(client)
    scope = dict(kind="selected_objects", project_ids=[pid])
    for bad in (
        dict(kind="selected_objects"),
        dict(scope, kind="all"),
        dict(scope, project_ids=[pid, pid]),
        dict(scope, task_ids=[tid]),
    ):
        assert confirmed_post(client, "/ai/questions", scope=bad, **data).status_code == 422
    body, _ = review(client, scope=scope, **data)
    first = submit(client, body)
    drain(db)
    path = "/ai/requests/" + first["request_id"]
    assert client.get("/api/v1" + path).json()["data"]["state"] == "completed"
    calls = []
    monkeypatch.setattr(service, "invoke", lambda *_: calls.append(1))
    pending, _ = review(client, scope=scope, **data)
    submitted, _ = review(client, scope=scope, **data)
    submit(client, submitted)
    project(client, "edit", id=pid, title="下一季度", next_step="暂缓发布")
    assert client.post(API + "questions", json=pending).status_code == 409
    drain(db)
    assert calls == []
    assert post(client, path + "/actions", kind="note").status_code == 409
    source = client.get("/api/v1" + path).json()["data"]["evidence"][0]
    assert source["state"] == "unavailable" and not source["excerpt"]


def test_disabled_projects_and_promoted_tasks_cannot_be_selected(client):
    data, pid, tid, _ = prepare(client)
    project(client, "upgrade", id=tid)
    stale_task = dict(kind="selected_objects", include_tasks=True, task_ids=[tid])
    assert confirmed_post(client, "/ai/questions", scope=stale_task, **data).status_code == 409
    settings = batch(client, preview(client, {"projects_enabled": False}))
    client.headers["X-Feature-Version"] = settings["feature_state"]["version"]
    page = client.get(API + "materials", params={"ids": [pid, tid]}).json()["data"]
    assert not page["projects"] and not page["items"]
    blocked = dict(kind="selected_objects", project_ids=[pid])
    assert confirmed_post(client, "/ai/questions", scope=blocked, **data).status_code == 403


def test_project_validation_reports_first_citation_and_preserves_other_sources(client, db, monkeypatch):
    from sqlalchemy import delete, update
    from app.modules.projects.schema import projects

    data, pid, _, _ = prepare(client)
    ids = sorted([pid] + [project(client, "create", title=name)["id"] for name in ("夏季", "秋季")])
    scope = dict(kind="selected_objects", project_ids=ids[::-1])
    body, view = review(client, scope=scope, **data)
    assert [e["source_id"] for e in view["sources"]] == ids
    monkeypatch.setattr(service, "invoke", lambda *_: {
        "answer": "核对", "citations": [e["evidence_id"] for e in view["sources"]]})
    rid = submit(client, body)["request_id"]
    drain(db)
    path = "/ai/requests/" + rid
    with db.engine.begin() as conn:
        conn.execute(update(projects).where(projects.c.id == ids[0]).values(revision=2, title="新标题"))
        conn.execute(delete(projects).where(projects.c.id == ids[1]))
    rejected = post(client, path + "/actions", kind="note")
    assert rejected.status_code == 409
    assert rejected.json()["error"]["message"] == "来源内容或所选范围已变化，请重新核对"
    evidence = client.get("/api/v1" + path).json()["data"]["evidence"]
    assert {r["source_id"]: r["state"] for r in evidence} == {
        ids[0]: "unavailable", ids[1]: "unavailable", ids[2]: "active"}
    assert [r["excerpt"] for r in evidence if r["excerpt"]] == [view["sources"][2]["excerpt"]]
