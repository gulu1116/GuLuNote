import pytest
from app.core.types import uid
from app.worker.main import run_once
from api_client import post
from ai_commands import application, confirmed_post, enable


@pytest.mark.parametrize("separator", ["\n\n", ""])
def test_question_evidence_contains_late_matching_paragraph(client, db, separator):
    enable(client)
    nid = post(
        client,
        "/notes",
        title="长资料",
        markdown="背景资料。" * 2000 + separator + "关键结论：上传失败后需要人工核对。",
    ).json()["data"]["id"]
    pid = post(client, "/providers", display_name="摘录测试", kind="mock").json()["data"]["id"]
    request = confirmed_post(
        client,
        "/ai/questions",
        provider_id=pid,
        question="关键结论",
        scope={"kind": "selected_notes", "note_ids": [nid]},
    ).json()["data"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    assert result["state"] == "completed"
    assert "关键结论：上传失败后需要人工核对。" in result["evidence"][0]["excerpt"]
    assert len(result["evidence"][0]["excerpt"]) <= 6000


def test_ai_followup_uses_validated_history_and_generic_cancel_is_terminal(client, db, monkeypatch):
    enable(client)
    from app.modules.ai import service

    captured = []

    def invoke(p, secret, messages, kind):
        captured.append(messages)
        return {"answer": "有依据的回答", "citations": ["E1"]}

    monkeypatch.setattr(service, "invoke", invoke)
    nid = post(client, "/notes", title="上传", markdown="每小时重试").json()["data"]["id"]
    pid = post(client, "/providers", display_name="测试", kind="mock").json()["data"]["id"]
    first = confirmed_post(
        client,
        "/ai/questions",
        provider_id=pid,
        question="上传",
        scope={"kind": "selected_notes", "note_ids": [nid]},
    ).json()["data"]
    run_once(db)
    second = confirmed_post(
        client,
        "/ai/questions",
        provider_id=pid,
        question="继续解释",
        session_id=first["session_id"],
        scope={"kind": "selected_notes", "note_ids": [nid]},
    ).json()["data"]
    run_once(db)
    assert (
        client.get("/api/v1/ai/requests/" + second["request_id"]).json()["data"]["state"]
        == "completed"
    )
    assert len(captured) == 2 and any(m["role"] == "assistant" for m in captured[1])
    assert (
        confirmed_post(
            client,
            "/ai/questions",
            provider_id=pid,
            question="其他范围",
            session_id=first["session_id"],
            scope={"kind": "all"},
        ).status_code
        == 409
    )
    third = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, provider_id=pid, question="上传").json()["data"]
    post(client, "/jobs/" + third["job_id"] + "/cancel")
    assert (
        client.get("/api/v1/ai/requests/" + third["request_id"]).json()["data"]["state"]
        == "cancelled"
    )


def test_provider_checks_match_operation_and_keep_error_order(client):
    enable(client)
    row = post(client, "/providers", display_name="本机模拟", kind="mock").json()["data"]
    path = "/providers/" + row["id"]
    stale = dict(expected_revision="9")
    for suffix in ("/test", "/delete"):
        r = post(client, path + suffix, **stale)
        assert r.status_code == 409 and r.json()["error"]["code"] == "REVISION_CONFLICT"
    for kind, status in (("mock", 409), ("codex", 422)):
        r = client.put("/api/v1" + path, json=dict(
            operation_id=uid(), library_epoch=client.epoch, display_name="本机模拟", kind=kind, **stale))
        assert r.status_code == status
        assert r.json()["error"]["code"] == ("INVALID_INPUT" if status == 422 else "REVISION_CONFLICT")
    r = post(client, path + "/credentials", action="clear", **stale)
    assert r.status_code == 422 and r.json()["error"]["message"] == "此配置不使用 API 密钥"
    assert client.get("/api/v1/providers").json()["data"]["items"][0]["revision"] == "1"
    assert client.get("/api/v1/jobs").json()["data"]["items"] == []


@pytest.mark.parametrize("broken", ["request_id", "library", "epoch", "session"])
def test_job_summary_cannot_reveal_an_unreadable_request(client, db, broken):
    from sqlalchemy import func
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import requests, sessions

    enable(client)
    pid = post(client, "/providers", display_name="测试", kind="mock").json()["data"]["id"]
    nid = post(client, "/notes", title="独立记录", markdown="只供本人阅读").json()["data"]["id"]
    if broken == "session":
        created = confirmed_post(
            client, "/ai/questions", provider_id=pid,
            scope={"kind": "all"}, question="不可见的对话",
        ).json()["data"]
        prefix = "问答："
    else:
        created = confirmed_post(
            client, "/ai/analyses", provider_id=pid, note_id=nid, source_revision="1",
        ).json()["data"]
        prefix = "笔记分析："
    jid, rid = created["job_id"], created["request_id"]
    with db.engine.begin() as conn:
        if broken == "request_id":
            payload = func.json_set(jobs.c.payload_json, "$.request_id", uid())
            conn.execute(jobs.update().where(jobs.c.id == jid).values(payload_json=payload))
        elif broken == "session":
            conn.execute(sessions.update().where(sessions.c.id == created["session_id"]).values(library_id=uid()))
        else:
            fields = {"library_id" if broken == "library" else "epoch": uid()}
            conn.execute(requests.update().where(requests.c.id == rid).values(**fields))
    assert client.get("/api/v1/ai/requests/" + rid).status_code == 404
    items = client.get("/api/v1/jobs").json()["data"]["items"]
    job = next(item for item in items if item["id"] == jid)
    assert (job["summary"], job.get("result_url")) == (prefix + "已失效的资料", None)


def test_job_poll_paginates_large_results_in_creation_and_id_order(client, db):
    from datetime import datetime
    from app.infrastructure.schema import jobs

    enable(client)
    pid = post(client, "/providers", display_name="本地测试", kind="mock").json()["data"]["id"]
    path = f"/providers/{pid}/test"
    ids = sorted(post(client, path, expected_revision="1").json()["data"]["job_id"] for _ in range(4))
    order = [ids[-1], *ids[:-1]]
    large = {"report": "回读核对" * 120000}
    with db.engine.begin() as conn:
        for i, jid in enumerate(order):
            conn.execute(jobs.update().where(jobs.c.id == jid).values(
                created_at=datetime(2026, 11, 24 if not i else 23),
                result_json=large if i == 2 else {"row": i}, state="succeeded",
            ))
    cursor = None
    for index, jid in enumerate(order):
        page = client.get("/api/v1/jobs", params={"cursor": cursor or "", "limit": 1})
        assert page.status_code == 200
        data = page.json()["data"]
        row, = data["items"]
        assert row["id"] == jid
        assert row["result_json"] == (large if index == 2 else {"row": index})
        assert data["has_more"] == bool(data["next_cursor"]) == (index < 3)
        cursor = data["next_cursor"]


@pytest.mark.parametrize("foreign", [False, True])
def test_job_title_resolves_provider_ids_only_in_the_current_library(client, db, foreign):
    from app.modules.ai.schema import providers

    enable(client)
    pid = post(client, "/providers", display_name="原模型", kind="mock").json()["data"]["id"]
    # A legacy client can supply a trailing space. MySQL CHAR matches the stored ID on submit.
    suffix = "" if foreign else "%20"
    job = post(client, f"/providers/{pid}{suffix}/test", expected_revision="1").json()["data"]
    if foreign:
        with db.engine.begin() as conn:
            conn.execute(providers.update().where(providers.c.id == pid).values(library_id=uid()))
    listing = client.get("/api/v1/jobs").json()["data"]["items"]
    item = next(r for r in listing if r["id"] == job["job_id"])
    assert item["summary"] == "连接测试：" + ("已删除的服务" if foreign else "原模型")
    if not foreign:
        from app.modules import features

        for status in ("pending", "succeeded"):
            if status == "succeeded":
                assert run_once(db)
            provider, = client.get("/api/v1/providers").json()["data"]["items"]
            assert provider["last_test_status"] == status
            with db.engine.connect() as conn:
                assert features.read(conn, db.identity(conn))[1]["verified"] == (
                    [pid] if status == "succeeded" else []
                )


@pytest.mark.parametrize("action", ["cancel", "delete", "codex/logout"])
def test_ai_stop_preserves_finished_attempts_and_only_cancels_its_own_jobs(client, db, monkeypatch, action):
    from sqlalchemy import select
    from app.infrastructure.schema import jobs
    from app.modules.ai import codex
    from app.modules.ai.schema import requests, sessions
    from app.worker import queue

    enable(client)
    monkeypatch.setattr(codex, "call", lambda *args, **kwargs: {"authenticated": False})
    pid = post(client, "/providers", display_name="本机", kind="codex", model="local").json()["data"]["id"]
    note = post(client, "/notes", title="归属", markdown="资料").json()["data"]["id"]

    def submit():
        return confirmed_post(
            client, "/ai/questions", provider_id=pid, question="归属",
            scope={"kind": "selected_notes", "note_ids": [note]},
        ).json()["data"]

    def state(conn):
        return (
            dict(conn.execute(select(requests.c.id, requests.c.state)).all()),
            {k: (s, c) for k, s, c in conn.execute(select(jobs.c.id, jobs.c.state, jobs.c.cancel_requested))},
        )

    # Failure before dispatch ends the attempt even while the stored request is still queued.
    finished = submit()
    queue.fail(db, queue.claim(db), "SOURCES_CHANGED")
    stalled = "/ai/requests/" + finished["request_id"]
    assert client.get("/api/v1" + stalled).json()["data"]["state"] == "needs_confirmation"
    active = submit()
    invalid = []
    with db.engine.begin() as conn:
        def copy(table, key):
            return dict(conn.execute(select(table).where(table.c.id == key)).mappings().one())

        request = copy(requests, active["request_id"])
        job = copy(jobs, active["job_id"])
        # A stale reference must not make another provider's completed answer cancellable.
        conn.execute(requests.insert().values({**request, "id": uid(), "provider_id": uid(), "state": "completed"}))
        for case in ("delete", "different_job", "foreign_job", "session", "past", "foreign"):
            rid, jid = uid(), uid()
            invalid.append(rid)
            req = {**request, "id": rid, "job_id": jid}
            linked = {**job, "id": jid, "dedupe_key": jid, "payload_json": {"request_id": rid}}
            if case == "delete":
                linked["type"] = "delete"
            elif case == "different_job":
                linked["payload_json"]["request_id"] = uid()
            elif case == "foreign_job":
                linked["library_id"] = uid()
            elif case == "session":
                req["session_id"] = uid()
                conn.execute(sessions.insert().values(
                    id=req["session_id"], library_id=uid(), epoch=req["epoch"],
                    title="其他", updated_at=req["created_at"],
                ))
            else:
                key = "epoch" if case == "past" else "library_id"
                req[key] = linked[key] = uid()
            conn.execute(requests.insert().values(req))
            conn.execute(jobs.insert().values(linked))
        expected_requests, expected_jobs = state(conn)
    expected_requests[active["request_id"]] = "cancelled"
    expected_jobs[active["job_id"]] = ("cancelled", True)
    if action == "cancel":
        assert post(client, stalled + "/cancel").is_success
        statuses = [post(client, f"/ai/requests/{rid}/cancel").status_code for rid in invalid]
        assert post(client, f"/ai/requests/{active['request_id']}/cancel").is_success
    else:
        assert post(client, f"/providers/{pid}/{action}", expected_revision="1").is_success

    assert client.get("/api/v1" + stalled).json()["data"]["state"] == "needs_confirmation"
    with db.engine.connect() as conn:
        if action == "delete":
            cleanup, payload = conn.execute(
                select(jobs.c.id, jobs.c.payload_json).where(jobs.c.type == "codex_auth_cleanup")
            ).one()
            assert payload["provider_id"] == pid and payload["revision"] == 2
            expected_jobs[cleanup] = ("pending", False)
        assert state(conn) == (expected_requests, expected_jobs)
    if action == "cancel":
        assert statuses == [404] * len(invalid)


@pytest.mark.parametrize("change", ["request", "job", "session", "reclaimed", "completed"])
@pytest.mark.parametrize("outcome", ["answer", "error"])
def test_provider_result_cannot_overwrite_a_reassigned_request(client, db, monkeypatch, change, outcome):
    from sqlalchemy import select, update
    from app.infrastructure.schema import jobs
    from app.modules.ai import service
    from app.modules.ai.schema import events, requests, sessions

    enable(client)
    pid = post(client, "/providers", display_name="模型", kind="mock").json()["data"]["id"]
    note = post(client, "/notes", title="回执", markdown="内容").json()["data"]["id"]
    sent = confirmed_post(
        client, "/ai/questions", provider_id=pid, question="内容",
        scope={"kind": "selected_notes", "note_ids": [note]},
    ).json()["data"]
    rid = sent["request_id"]
    read = select(requests).where(requests.c.id == rid)
    expected = {}

    def receive(*args):
        # Simulate a restored or repaired link while the external call is in flight.
        with db.engine.begin() as conn:
            row = conn.execute(read).mappings().one()
            assert row["dispatch_state"] == "handed_off"
            target = update(requests).where(requests.c.id == rid)
            work = update(jobs).where(jobs.c.id == sent["job_id"])
            if change == "request":
                conn.execute(target.values(job_id=uid()))
            elif change == "job":
                payload = conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == sent["job_id"]))
                conn.execute(work.values(payload_json={**payload, "request_id": uid()}))
            elif change == "session":
                conn.execute(update(sessions).where(sessions.c.id == row["session_id"]).values(library_id=uid()))
            elif change == "reclaimed":
                conn.execute(work.values(attempt=2, lease_token=uid()))
            else:
                conn.execute(target.values(state="completed", result_json={"answer": "保留内容"}))
            expected.update(conn.execute(read).mappings().one())
        if outcome == "error":
            raise OSError("delivery unknown")
        return {"answer": "迟到的答复", "citations": ["E1"]}

    monkeypatch.setattr(service, "invoke", receive)
    assert run_once(db)
    with db.engine.connect() as conn:
        assert dict(conn.execute(read).mappings().one()) == expected
        assert not conn.scalar(select(events.c.event_id).where(events.c.request_id == rid))


def test_permission_change_pauses_jobs_without_cancelling_unrelated_answers(client, db):
    from sqlalchemy import select
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import requests
    from app.worker.queue import claim

    enable(client)
    pid = post(client, "/providers", display_name="模型", kind="mock").json()["data"]["id"]
    note = post(client, "/notes", title="权限", markdown="保留内容").json()["data"]["id"]
    active = confirmed_post(
        client, "/ai/questions", provider_id=pid, question="内容",
        scope={"kind": "selected_notes", "note_ids": [note]},
    ).json()["data"]
    assert claim(db)["id"] == active["job_id"]
    check = post(client, f"/providers/{pid}/test", expected_revision="1").json()["data"]["job_id"]
    with db.engine.begin() as conn:
        row = conn.execute(select(requests).where(requests.c.id == active["request_id"])).mappings().one()
        # Simulate broken links left in a historical snapshot. Only the mutually bound pair is live.
        protected = [
            dict(row, id=uid(), state="completed", result_json={"answer": "保留"}),
            dict(row, id=uid(), library_id=uid()),
            dict(row, id=uid(), epoch=uid()),
            dict(row, id=uid(), job_id=check),
        ]
        conn.execute(requests.insert(), protected)

    enable(client, False)
    with db.engine.connect() as conn:
        for old in protected:
            assert conn.execute(select(requests).where(requests.c.id == old["id"])).mappings().one() == old
        assert conn.scalar(select(requests.c.state).where(requests.c.id == active["request_id"])) == "cancelled"
        rows = conn.execute(select(jobs.c.id, jobs.c.state, jobs.c.lease_token, jobs.c.last_error).where(
            jobs.c.id.in_([active["job_id"], check])
        ))
        assert {k: (state, lease, error) for k, state, lease, error in rows} == {
            k: ("needs_confirmation", None, "AUTHORIZATION_CHANGED") for k in (active["job_id"], check)
        }


def test_probe_reads_parameters_once_and_rechecks_revision_before_publish(client, db, monkeypatch, sql_calls):
    from sqlalchemy import event
    from app.modules.ai import service

    enable(client)
    params = {"scenario": "success"}
    p = post(client, "/providers", display_name="测试", kind="mock", parameters=params).json()["data"]
    path = "/providers/" + p["id"]
    sql_calls.clear()
    job = post(client, path + "/test", expected_revision="1").json()["data"]
    assert not any("parameters_json" in sql for sql in sql_calls)
    reads = []

    def change(config, secret, messages, kind):
        assert config["parameters_json"] == params
        client.put("/api/v1" + path, json=dict(
            operation_id=uid(), library_epoch=client.epoch, expected_revision="1",
            display_name="修改后", kind="mock",
        )).raise_for_status()
        return {"answer": "ok"}

    def record(conn, cursor, sql, *args):
        if "WHERE provider_configs.id =" in sql:
            reads.append("parameters_json" in sql)

    monkeypatch.setattr(service, "invoke", change)
    event.listen(db.engine, "before_cursor_execute", record)
    try:
        assert run_once(db)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    result = client.get("/api/v1/jobs/" + job["job_id"]).json()["data"]
    assert result["last_error"] == "PROVIDER_CHANGED" and not result["result_json"]
    assert reads == [True, False, False]


def test_provider_edit_test_delete_and_job_listing(client, db):
    enable(client)
    p = post(client, "/providers", display_name="测试", kind="mock").json()["data"]
    edited = client.put(
        "/api/v1/providers/" + p["id"],
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "1",
            "display_name": "修改后",
            "kind": "mock",
        },
    ).json()["data"]
    job = post(client, f"/providers/{p['id']}/test", expected_revision=edited["revision"]).json()[
        "data"
    ]
    run_once(db)
    assert client.get("/api/v1/jobs/" + job["job_id"]).json()["data"]["state"] == "succeeded"
    tested = client.get("/api/v1/providers").json()["data"]["items"][0]
    assert tested["verified"] is True and tested["last_test_status"] == "succeeded"
    assert client.get("/api/v1/jobs").json()["data"]["items"][0]["id"] == job["job_id"]
    assert post(client, f"/providers/{p['id']}/delete", expected_revision="1").status_code == 409
    assert (
        post(
            client, f"/providers/{p['id']}/delete", expected_revision=edited["revision"]
        ).status_code
        == 200
    )


def test_ai_new_folder_and_tags_apply_atomically_and_invalid_result_is_terminal(
    client, db, monkeypatch
):
    enable(client)
    from app.modules.ai import service

    root = next(
        r["root_folder_id"]
        for r in client.get("/api/v1/sections").json()["data"]["items"]
        if r["code"] == "work"
    )
    nid = post(client, "/notes", title="原文", markdown="保持正文").json()["data"]["id"]
    pid = post(client, "/providers", display_name="模拟分析", kind="mock").json()["data"]["id"]
    proposal = {"parent_id": root, "segments": ["新路径"], "reason": "明确确认"}
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "摘要",
            "keywords": ["原文"],
            "folder_candidates": [],
            "new_folder_proposals": [proposal],
            "tag_suggestions": ["标签"],
        },
    )
    request = confirmed_post(
        client, "/ai/analyses", note_id=nid, source_revision="1", provider_id=pid
    ).json()["data"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + request["request_id"]).json()["data"]
    applied = post(
        client,
        f"/ai/analyses/{request['request_id']}/apply",
        **application(result),
        new_folder_proposal=proposal,
        tag_names=["标签"],
    )
    assert applied.status_code == 200
    note = client.get("/api/v1/notes/" + nid).json()["data"]
    assert note["markdown"] == "保持正文" and note["tags"] == ["标签"]
    assert (
        client.get(f"/api/v1/folders/{note['folder_id']}/path").json()["data"]["items"][-1]["name"]
        == "新路径"
    )
    monkeypatch.setattr(service, "invoke", lambda *args: {"answer": "错误结构", "citations": [{}]})
    bad = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, provider_id=pid, question="原文").json()["data"]
    assert run_once(db)
    assert (
        client.get("/api/v1/ai/requests/" + bad["request_id"]).json()["data"]["state"]
        == "needs_confirmation"
    )


@pytest.mark.parametrize("endpoint", ["https://first.example/v1", "https://second.example/v1"])
def test_provider_endpoint_change_does_not_reuse_other_service_secret(client, endpoint):
    p = post(
        client,
        "/providers",
        display_name="测试",
        kind="openai_compatible_chat_completions",
        endpoint="https://first.example/v1",
        model="synthetic",
    ).json()["data"]
    post(
        client,
        f"/providers/{p['id']}/credentials",
        expected_revision="1",
        action="set",
        secret="synthetic-only",
    )
    r = client.put(
        "/api/v1/providers/" + p["id"],
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "2",
            "display_name": "测试",
            "kind": "openai_compatible_chat_completions",
            "endpoint": endpoint,
            "model": "synthetic",
        },
    )
    assert r.status_code == 200
    configured = next(
        x for x in client.get("/api/v1/providers").json()["data"]["items"] if x["id"] == p["id"]
    )
    assert configured["key_configured"] == (endpoint == "https://first.example/v1")


@pytest.mark.parametrize(
    "endpoint", ["https://", "https://[broken", "https://example.org:not-a-port"]
)
def test_invalid_provider_endpoint_returns_validation_error(client, endpoint):
    assert (
        post(
            client,
            "/providers",
            display_name="地址校验",
            kind="openai_compatible_chat_completions",
            endpoint=endpoint,
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "scope",
    [
        {"kind": []},
        {"kind": "folder"},
        {"kind": "section", "section_id": None},
        {"kind": "selected_notes", "note_ids": [{}]},
    ],
)
def test_invalid_ai_scope_returns_validation_error(client, scope):
    enable(client)
    p = post(client, "/providers", display_name="范围校验", kind="mock").json()["data"]
    assert (
        confirmed_post(
            client, "/ai/questions", provider_id=p["id"], question="有效问题", scope=scope
        ).status_code
        == 422
    )
