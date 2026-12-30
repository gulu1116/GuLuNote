import json

import pytest
from app.modules.ai import service
from app.modules.ai.analysis_context import split_document
from app.worker.main import run_once
from api_client import post
from ai_commands import application, confirmed_post, enable


def setup_analysis(client, text="正文"):
    note = post(client, "/notes", title="分析测试", markdown=text).json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    fields = dict(note_id=note["id"], source_revision=note["revision"], provider_id=provider["id"])
    return note, fields


@pytest.mark.parametrize("fault", ["library", "epoch", "payload", "session", "type", "cancelled"])
def test_analysis_reuses_only_an_active_matching_attempt(client, db, fault):
    from sqlalchemy import select
    from app.core.types import now, uid
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import requests, sessions

    enable(client)
    note, fields = setup_analysis(client)

    def submit():
        return confirmed_post(client, "/ai/analyses", **fields).json()["data"]

    first = submit()
    rid, jid = first["request_id"], first["job_id"]
    with db.engine.begin() as conn:
        if fault in ("session", "cancelled"):
            if fault == "session":
                sid = uid()
                conn.execute(sessions.insert().values(
                    id=sid, library_id=uid(), epoch=client.epoch, title="另一资料库", updated_at=now(),
                ))
                changes = {"session_id": sid}
            else:
                changes = {"state": "cancelled"}
            conn.execute(requests.update().where(requests.c.id == rid).values(**changes))
        else:
            payload = conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == jid))
            changes = {
                "payload": {"payload_json": {**payload, "request_id": uid()}},
                "library": {"library_id": uid()},
                "epoch": {"epoch": uid()},
                "type": {"type": "delete"},
            }
            conn.execute(jobs.update().where(jobs.c.id == jid).values(**changes[fault]))

    fresh = submit()
    assert fresh["request_id"] != rid and fresh["job_id"] != jid
    assert not fresh.get("reused")
    again = submit()
    assert again["request_id"] == fresh["request_id"] and again["reused"]
    state = client.get(f"/api/v1/notes/{note['id']}/ai-state").json()["data"]
    assert state["active"]["id"] == fresh["request_id"]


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


def test_analysis_views_resolve_ties_and_report_each_job_state(client, db):
    from sqlalchemy import select, update
    from app.core.types import now
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import requests

    enable(client)
    note, fields = setup_analysis(client)
    ids = []
    for i in range(3):
        if i:
            fields["provider_id"] = post(client, "/providers", display_name=f"分析{i}", kind="mock").json()["data"]["id"]
        ids.append(confirmed_post(client, "/ai/analyses", **fields).json()["data"]["request_id"])
        assert run_once(db)
    success, active, current = sorted(ids)
    with db.engine.begin() as conn:
        conn.execute(update(requests).where(requests.c.id.in_(ids)).values(created_at=now()))
        for rid, status in ((current, "failed"), (active, "retry_wait")):
            conn.execute(update(requests).where(requests.c.id == rid).values(state="queued"))
            job = conn.scalar(select(requests.c.job_id).where(requests.c.id == rid))
            conn.execute(update(jobs).where(jobs.c.id == job).values(state=status))
    path = "/api/v1/notes/" + note["id"]
    state = client.get(path + "/ai-state").json()["data"]
    assert state["current"]["id"] == current and state["current"]["state"] == "failed"
    assert state["active"]["id"] == active and state["active"]["state"] == "queued"
    assert state["latest_success"]["id"] == success
    detail = client.get(path + "/analysis").json()["data"]
    assert detail.pop("evidence")
    assert detail == state["latest_success"]


def test_analysis_reuses_checked_note_only_within_the_requested_scope(client, db, sql_calls):
    from app.core.types import now
    from app.modules.ai.schema import requests
    from app.modules.notes.schema import notes

    enable(client)
    note, fields = setup_analysis(client)
    other = post(client, "/notes", title="范围之外", markdown="正文").json()["data"]
    rid = confirmed_post(client, "/ai/analyses", **fields).json()["data"]["request_id"]
    assert run_once(db)
    path = "/api/v1/notes/" + note["id"]
    calls = []
    for archived, include, selected, state in (
        (False, False, note, "active"), (True, False, note, "unavailable"),
        (True, True, note, "active"), (False, True, other, "unavailable"),
    ):
        with db.engine.begin() as conn:
            conn.execute(notes.update().where(notes.c.id == note["id"]).values(
                archived_at=now() if archived else None))
            scope = dict(kind="selected_notes", include_archived=include, note_ids=[selected["id"]])
            conn.execute(requests.update().where(requests.c.id == rid).values(scope_json=scope))
        detail = client.get("/api/v1/ai/requests/" + rid).json()["data"]
        assert detail["evidence"][0]["state"] == state
        sql_calls.clear()
        assert client.get(path + "/analysis").json()["data"] == detail
        detail.pop("evidence")
        assert client.get(path + "/ai-state").json()["data"] == dict(
            current=detail, active=None, latest_success=detail)
        calls.append((sum("FROM notes " in q for q in sql_calls),
                      sum("FROM ai_requests" in q for q in sql_calls)))
    assert calls == [(2, 2)] * 3 + [(4, 2)]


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
    from unittest.mock import patch
    from app.modules.notes.document_parser import parser

    enable(client)
    original = "开始\n\n" + ("一段正文\n\n" * 4500) + "最终结论：必须保留。"
    note, fields = setup_analysis(client, original)
    seen = []

    def invoke(p, secret, messages, kind):
        seen.append(json.loads(messages[-1]["content"]))
        return {"summary": "结论", "keywords": [], "tag_suggestions": [], "folder_candidates": []}

    monkeypatch.setattr(service, "invoke", invoke)
    rid = confirmed_post(client, "/ai/analyses", **fields).json()["data"]["request_id"]
    with patch.object(parser, "parse", wraps=parser.parse) as parse:
        assert run_once(db)
    # Claim and worker review independently. Handoffs recheck the inputs, not the Markdown grammar.
    assert [call.args[0] for call in parse.call_args_list] == [original, original]
    result = client.get(f"/api/v1/ai/requests/{rid}").json()["data"]
    assert result["state"] == "completed"
    excerpts = [s["evidence"][0]["excerpt"] for s in seen if "evidence" in s]
    assert "".join(excerpts) == original
    assert result["result_json"]["coverage"]["complete"]
    assert client.get(f"/api/v1/notes/{note['id']}").json()["data"]["markdown"] == original
    parts, covered = split_document("x" * 300000)
    assert len(parts) == 24 and covered == 288000


def test_analysis_stops_before_next_part_if_note_changes(client, db, monkeypatch):
    from note_commands import edit

    enable(client)
    note, fields = setup_analysis(client, "甲" * 13000)
    calls = []

    def invoke(p, secret, messages, kind):
        calls.append(json.loads(messages[-1]["content"])["part"])
        edit(client, note, "乙" * 13000)
        return {"summary": "旧摘要", "keywords": [], "tag_suggestions": [], "folder_candidates": []}

    monkeypatch.setattr(service, "invoke", invoke)
    rid = confirmed_post(client, "/ai/analyses", **fields).json()["data"]["request_id"]
    assert run_once(db)
    result = client.get(f"/api/v1/ai/requests/{rid}").json()["data"]
    assert calls == [1]
    assert result["state"] == "needs_confirmation"
    assert result["result_json"]["error"] == "STALE_ANALYSIS"
    assert client.get(f"/api/v1/notes/{note['id']}").json()["data"]["markdown"] == "乙" * 13000


def test_directory_scores_keep_repeated_terms_and_reset_for_each_note(client, db):
    from app.core.types import uid
    from app.infrastructure.uow import ReadContext
    from app.modules.ai.analysis_context import directory_context, directory_index
    from app.modules.ai.schema import classification_preferences

    roots = client.get("/api/v1/sections").json()["data"]["items"]
    root = next(s["root_folder_id"] for s in roots if s["code"] == "work")
    single, repeated, other, source, preferred = [
        post(client, "/folders", parent_id=root, name=name).json()["data"]["id"]
        for name in ["A MySQL", "Z mysql MYSQL", "X postgres", "B source", "C preferred"]
    ]
    with db.engine.begin() as conn:
        tx = ReadContext(conn, db.identity(conn))
        conn.execute(classification_preferences.insert().values(
            id=uid(), library_id=tx.lid, folder_id=preferred, keyword="MySQL", enabled=True
        ))
        index = directory_index(tx)

        def ranked(text):
            note = {"folder_id": source, "markdown": text, "title": ""}
            return [r["folder_id"] for r in directory_context(tx, note, index) if r["parent_id"]]

        assert ranked("mysql") == [preferred, source, repeated, single, other]
        # "re" in Postgres matches twice in "preferred", even without the preference.
        assert ranked("Postgres") == [source, other, preferred, single, repeated]
        assert ranked("YS") == [source, repeated, single, preferred, other]


def test_directory_candidates_are_ranked_across_large_tree(client, db):
    from app.infrastructure.uow import internal
    from app.modules.catalog.service import create
    from app.modules.ai.analysis_context import directory_context
    from app.modules.notes.read import get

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
