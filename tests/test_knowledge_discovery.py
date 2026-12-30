"""Regression coverage uses real PDF extraction and deterministic model replies."""

from datetime import timedelta
from sqlalchemy import select, update
from app.core.types import uid, now
from app.modules.ai import service
from app.modules.ai.schema import citations, documents, providers
from app.modules.notes.schema import notes
from api_client import bootstrap, edit_scope as scope, post
from trash_commands import recycle
from ai_commands import confirmed_post, enable, review, submit
from library_state import drain, snapshot
from pdf_commands import pdf_bytes, setup_pdf, upload_pdf as upload


def test_real_pdf_extraction_page_citations_and_saved_sources(client, db, monkeypatch):
    enable(client)
    note, aid, p = setup_pdf(client, db)
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {"answer": "Check the PDF timeout guidance [E2]", "citations": ["E2"]},
    )
    r = confirmed_post(
        client,
        "/ai/questions",
        question="timeout checking logs",
        provider_id=p["id"],
        scope={"kind": "selected_notes", "note_ids": [note["id"]], "pdf_asset_ids": [aid], "pdf_pages": {aid: [2, 1]}},
    ).json()["data"]
    drain(db)
    result = client.get("/api/v1/ai/requests/" + r["request_id"]).json()["data"]
    assert result["state"] == "completed"
    pages = [e for e in result["evidence"] if e["source_kind"] == "pdf"]
    assert pages[0]["anchor"] == "2" and "checking logs" in pages[0]["excerpt"]
    assert result["context_summary"]["pdf"][0]["selected_pages"] == [2, 1]
    saved = post(
        client, f"/ai/requests/{r['request_id']}/actions", kind="note", title="PDF summary"
    ).json()["data"]
    body = client.get("/api/v1/notes/" + saved["id"]).json()["data"]["markdown"]
    assert f"/assets/{aid}/pdf#page=2" in body
    preview = client.get(f"/api/v1/assets/{aid}/pdf")
    assert preview.status_code == 200 and preview.headers["content-type"] == "application/pdf"
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"] == note["markdown"]


def test_pdf_status_keeps_duplicates_and_first_owner_error(client, db, sql_calls):
    enable(client)
    _, ready, _ = setup_pdf(client, db)
    other = post(client, "/notes", title="另一个所有者").json()["data"]
    pending = upload(client, other["id"], pdf_bytes(["Not extracted"]))

    def read(*ids):
        return client.get("/api/v1/ai/documents", params={"asset_ids": ",".join(ids)})

    ids = [ready, pending, ready + " ", pending] * 12
    sql_calls.clear()
    rows = read(*ids).json()["data"]["items"]
    assert [r["asset_id"] for r in rows] == ids
    assert [r["state"] for r in rows] == ["ready", "not_extracted"] * 24
    assert len(sql_calls) <= 7
    assert not any("pages_json" in sql or "notes.markdown" in sql for sql in sql_calls)

    current = client.get("/api/v1/notes/" + other["id"]).json()["data"]
    assert recycle(client, "note", other["id"], current["revision"]).is_success
    missing = uid()
    for items, code in [([ready, pending, missing], "NOTE_DELETED"), ([missing, pending], "ASSET_DELETED")]:
        response = read(*items)
        assert response.status_code == 410 and response.json()["error"]["code"] == code


def test_pdf_status_and_preview_leave_the_library_write_marker_unchanged(client, db):
    from app.infrastructure.schema import heads

    note = post(client, "/notes", title="PDF").json()["data"]
    content = pdf_bytes(["Read only"])
    aid = upload(client, note["id"], content)

    def marker():
        with db.engine.connect() as conn:
            return tuple(conn.execute(select(heads.c.write_seq, heads.c.first_write_seq)).one())

    before = marker()
    status = client.get("/api/v1/ai/documents", params={"asset_ids": aid})
    assert status.json()["data"]["items"][0]["state"] == "not_extracted"
    after_status = marker()
    preview = client.get(f"/api/v1/assets/{aid}/pdf")
    assert preview.status_code == 200 and preview.content == content
    assert [after_status, marker()] == [before, before]


def test_pdf_card_sources_require_the_linked_owner_and_visible_ancestors(client, db):
    from hashlib import sha256
    from app.infrastructure.uow import locked_tx
    from app.modules.ai.knowledge_sources import inspect
    from app.modules.catalog.schema import folders

    sections = client.get("/api/v1/bootstrap").json()["data"]["sections"]
    root = next(s["root_folder_id"] for s in sections if s["code"] == "work")
    parent = post(client, "/folders", parent_id=root, name="上级").json()["data"]["id"]
    folder = post(client, "/folders", parent_id=parent, name="资料").json()["data"]["id"]
    nid = post(client, "/notes", folder_id=folder, title="资料").json()["data"]["id"]
    body = pdf_bytes(["First", "Second"])
    aid = upload(client, nid, body)
    item = dict(kind="pdf", id=aid, note_id=nid, content_hash=sha256(body).hexdigest(),
                title="pdf", excerpt="private", path=["资料"])
    sources = [item, dict(item, note_id=uid()), dict(item, content_hash="old"), dict(item, id=uid()), item]
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        live = inspect(tx, sources)
        assert [s["status"] for s in live] == ["current", "missing", "changed", "missing", "current"]
        assert live[1]["excerpt"] == live[3]["current_excerpt"] == ""
        conn.execute(update(folders).where(folders.c.id == parent).values(state="deleting"))
        hidden = inspect(tx, sources)
        assert all(s["status"] == "missing" and not s["excerpt"] and not s["path"] for s in hidden)
        assert "status" not in item and item["excerpt"] == "private"


def test_pdf_retry_replaces_stale_pages_and_rechecks_the_original_at_publication(client, db, sql_calls):
    from sqlalchemy import event
    from app.worker.main import run_once

    note = post(client, "/notes").json()["data"]
    aid = upload(client, note["id"], pdf_bytes(["Current page"]))
    drain(db)
    route = f"/assets/{aid}/ai-text"
    first = post(client, route).json()["data"]
    post(client, "/jobs/" + first["job_id"] + "/cancel").raise_for_status()
    read = select(documents).where(documents.c.asset_id == aid)
    with db.engine.begin() as conn:
        conn.execute(update(documents).where(documents.c.asset_id == aid).values(
            pages_json=[{"text": "stale"}], coverage_json={"partial": True}
        ))
    sql_calls.clear()
    retry = post(client, route).json()["data"]
    assert retry["job_id"] != first["job_id"] and retry["state"] == "queued"
    assert sum("ai_asset_documents" in sql for sql in sql_calls) == 2
    assert post(client, route).json()["data"] == retry
    with db.engine.connect() as conn:
        before = conn.execute(read).one()
        assert before.job_id == retry["job_id"] and not before.pages_json and not before.coverage_json

    checks = []

    def record(conn, cursor, sql, *args):
        if "FROM jobs" in sql and "FOR UPDATE" in sql and "SKIP LOCKED" not in sql:
            checks.append("lease")
        if "FROM assets" in sql:
            checks.append("asset")

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        assert run_once(db)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    assert checks == ["lease", "asset", "lease", "asset"]
    with db.engine.connect() as conn:
        after = conn.execute(read).one()
        assert after.state == "ready" and after.sha256 == before.sha256
        assert "Current page" in after.pages_json[0]["text"]
    assert post(client, route).json()["data"] == {**retry, "state": "ready"}


def test_pdf_detached_during_extraction_cannot_publish_pages(client, db, monkeypatch):
    from app.modules.ai import documents as extraction
    from app.infrastructure.schema import jobs

    note = post(client, "/notes").json()["data"]
    aid = upload(client, note["id"], pdf_bytes(["Do not publish"]))
    job = post(client, f"/assets/{aid}/ai-text").json()["data"]
    extract = extraction.limited_run

    def detach(*args, **kwargs):
        result = extract(*args, **kwargs)
        post(client, f"/notes/{note['id']}/assets/{aid}/detach",
             expected_revision=note["revision"]).raise_for_status()
        return result

    monkeypatch.setattr(extraction, "limited_run", detach)
    drain(db)
    with db.engine.connect() as conn:
        assert conn.scalar(select(jobs.c.last_error).where(jobs.c.id == job["job_id"])) == "ASSET_DELETED"
        assert not conn.scalar(select(documents.c.pages_json).where(documents.c.asset_id == aid))


def test_pdf_failure_states_and_partial_coverage(client, db):
    note = post(client, "/notes").json()["data"]
    for body, code in [
        (pdf_bytes([""]), "PDF_NO_TEXT"),
        (pdf_bytes(["secret"], True), "PDF_ENCRYPTED"),
        (b"%PDF-invalid", "PDF_INVALID"),
    ]:
        aid = upload(client, note["id"], body)
        post(client, f"/assets/{aid}/ai-text")
        drain(db)
        state = client.get("/api/v1/ai/documents?asset_ids=" + aid).json()["data"]["items"][0]
        assert state["state"] == "failed" and state["error"] == code
    aid = upload(client, note["id"], pdf_bytes(["first", "", "third"]))
    post(client, f"/assets/{aid}/ai-text")
    drain(db)
    state = client.get("/api/v1/ai/documents?asset_ids=" + aid).json()["data"]["items"][0]
    assert (
        state["state"] == "ready"
        and state["coverage"]["partial"]
        and state["coverage"]["empty_pages"] == [2]
    )


def test_pdf_scope_and_detach_invalidate_results_and_cache(client, db):
    from app.worker.queue import claim

    note, aid, p = setup_pdf(client, db)
    outside = post(client, "/notes", title="outside").json()["data"]
    scope = dict(kind="selected_notes", note_ids=[outside["id"]], pdf_asset_ids=[aid])
    values = dict(question="timeout", provider_id=p["id"], scope=scope)
    for status, code in [(403, "FEATURE_DISABLED"), (409, "UPGRADE_REQUIRED")]:
        if status == 409:
            enable(client)
        legacy = post(client, "/ai/questions", **values)
        assert legacy.status_code == status and legacy.json()["error"]["code"] == code
        assert claim(db) is None

    boot = bootstrap(client)
    scope["pdf_pages"] = {aid: [2]}
    denied = post(
        client, "/ai/scope-preview", library_id=boot["library_id"],
        authorization_version=boot["authorization_version"], expected_provider_revision="1",
        **values,
    )
    assert denied.status_code == 422 and denied.json()["error"]["code"] == "AGENT_SCOPE_VIOLATION"
    assert claim(db) is None
    scope["note_ids"] = [note["id"]]
    body, view = review(client, **values)
    assert view["context"]["pdf"][0]["selected_pages"] == [2]
    r = submit(client, body)
    drain(db)
    request_url = "/api/v1/ai/requests/" + r["request_id"]
    download = f"/api/v1/assets/{aid}/download"
    original = client.get(download)
    assert original.status_code == 200 and original.content.startswith(b"%PDF")

    def pages(result):
        return [e for e in result["evidence"] if e["source_kind"] == "pdf" and e["source_id"] == aid]

    stored_pages = select(citations).where(
        citations.c.request_id == r["request_id"], citations.c.source_kind == "pdf",
        citations.c.source_id == aid,
    )
    completed = client.get(request_url).json()["data"]
    assert completed["state"] == "completed" and completed["result_json"]["answer"]
    assert any("checking logs" in e["excerpt"] for e in pages(completed))
    with db.engine.connect() as conn:
        indexed = conn.execute(select(documents).where(documents.c.asset_id == aid)).one()
        assert indexed.state == "ready" and len(indexed.pages_json) == 2

    detached = post(
        client, f"/notes/{note['id']}/assets/{aid}/detach", expected_revision=note["revision"]
    )
    assert detached.status_code == 200
    hidden = client.get(request_url).json()["data"]
    assert hidden["state"] == "completed" and hidden["result_json"] == completed["result_json"]
    assert len(pages(hidden)) == len(pages(completed))
    assert all(not e["excerpt"] and e["state"] == "unavailable" for e in pages(hidden))
    assert client.get(download).content == original.content
    with db.engine.connect() as conn:
        assert conn.execute(select(documents).where(documents.c.asset_id == aid)).one() == indexed
        assert any("checking logs" in e.excerpt for e in conn.execute(stored_pages))

    preview = post(client, "/deletion-previews/originals", asset_id=aid).json()["data"]
    assert not preview["protected"] and preview["sha256"] == indexed.sha256
    confirmed = post(client, "/deletions/originals", asset_id=aid, preview_token=preview["preview_token"])
    assert confirmed.status_code == 200
    drain(db)
    assert client.get(download).status_code == 410
    assert not (db.asset_root / aid / "original").exists()
    result = client.get(request_url).json()["data"]
    assert len(pages(result)) == len(pages(completed))
    assert result["state"] == "sources_deleted" and result["result_json"] is None
    assert all(not e["excerpt"] for e in result["evidence"] if e["source_kind"] == "pdf")
    with db.engine.connect() as conn:
        assert not conn.scalar(select(documents.c.asset_id).where(documents.c.asset_id == aid))
        stored = conn.execute(stored_pages).all()
        assert len(stored) == len(pages(completed))
        assert all(e.state == "deleted" and not e.excerpt for e in stored)


def test_weekly_reads_recent_notes_and_confirmed_task_scope(client, db, monkeypatch):
    enable(client)
    old = post(client, "/notes", title="old", markdown="older history").json()["data"]
    fresh = post(client, "/notes", title="new", markdown="Current decision: retain logs.").json()[
        "data"
    ]
    with db.engine.begin() as conn:
        conn.execute(
            update(notes)
            .where(notes.c.id == old["id"])
            .values(updated_at=now() - timedelta(days=10))
        )
    task_ids = [post(client, "/tasks", title=f"Follow up {i}", note_ids=[fresh["id"]]).json()["data"]["id"]
                for i in range(6)]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    seen = []

    def invoke(p, secret, messages, kind):
        import json

        seen.append(json.loads(messages[-1]["content"]))
        return {"answer": "Recent decision and pending action [E1] [E2]", "citations": ["E1", "E2"]}

    monkeypatch.setattr(service, "invoke", invoke)
    r = confirmed_post(
        client,
        "/ai/questions",
        question="weekly review",
        workflow="weekly",
        provider_id=p["id"],
        scope={"kind": "all", "include_tasks": True, "task_ids": task_ids[:4]},
    ).json()["data"]
    drain(db)
    result = client.get("/api/v1/ai/requests/" + r["request_id"]).json()["data"]
    assert result["state"] == "completed"
    assert (
        result["context_summary"]["tasks_available"] == 4
        and result["context_summary"]["tasks_read"] == 4
    )
    assert {e["note_id"] for e in result["evidence"] if e["source_kind"] == "note"} == {fresh["id"]}
    assert {e["source_id"] for e in result["evidence"] if e["source_kind"] == "task"} == set(task_ids[:4])
    assert any("未完成" in e["excerpt"] for e in seen[0]["evidence"])
    saved = post(
        client, f"/ai/requests/{r['request_id']}/actions", kind="note", title="weekly recap"
    )
    assert saved.status_code == 200
    body = client.get("/api/v1/notes/" + saved.json()["data"]["id"]).json()["data"]["markdown"]
    assert "/planner?task=" in body and "note:None" not in body


def test_task_version_changes_block_use_and_delete_is_disabled(client, db):
    enable(client)
    task = post(client, "/tasks", title="Review logs").json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    r = confirmed_post(
        client,
        "/ai/questions",
        question="review logs",
        provider_id=p["id"],
        scope={"kind": "all", "include_tasks": True, "task_ids": [task["id"]]},
    ).json()["data"]
    drain(db)
    changed = client.put(
        "/api/v1/tasks/" + task["id"] + "/completion",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "1",
            "completed": True,
            "library_id": task["library_id"],
            "edit_token": task["edit_token"],
        },
    )
    assert changed.status_code == 200
    assert (
        post(
            client, f"/ai/requests/{r['request_id']}/actions", kind="note", title="outdated"
        ).status_code
        == 409
    )
    url = "/api/v1/ai/requests/" + r["request_id"]
    before = client.get(url).json()["data"]
    assert post(client, f"/tasks/{task['id']}/delete", expected_revision="2").status_code == 409
    assert client.get(url).json()["data"] == before
    assert client.get("/api/v1/tasks/" + task["id"]).json()["data"]["revision"] == "2"


def test_related_explains_duplicates_and_rejects_legacy_hidden_archive(client, db):
    first = post(
        client,
        "/notes",
        title="MySQL connection pool",
        markdown="Connection pool timeout: check logs before increasing limits.",
    ).json()["data"]
    first = client.get("/api/v1/notes/" + first["id"]).json()["data"]
    duplicate = post(client, "/notes", title="Duplicate", markdown=first["markdown"]).json()["data"]
    other = post(
        client,
        "/notes",
        title="MySQL connection pool logs",
        markdown="The pool log shows timeout during reads.",
    ).json()["data"]
    post(client, "/notes", title="cooking", markdown="An unrelated recipe.")
    rows = client.get("/api/v1/notes/" + first["id"] + "/related").json()["data"]["items"]
    assert (
        rows[0]["id"] == duplicate["id"]
        and rows[0]["duplicate"]
        and rows[0]["reason"].startswith("正文相同")
    )
    assert any(r["id"] == other["id"] and "共同词语" in r["reason"] for r in rows)
    before = snapshot(db)
    rejected = client.put(
        "/api/v1/notes/" + duplicate["id"] + "/archive",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "1",
            "value": True,
        },
    )
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "EDIT_TOKEN_INVALID"
    assert snapshot(db) == before
    assert duplicate["id"] in [
        r["id"]
        for r in client.get("/api/v1/notes/" + first["id"] + "/related").json()["data"]["items"]
    ]
    assert duplicate["id"] in [
        r["id"]
        for r in client.get(
            "/api/v1/notes/" + first["id"] + "/related?include_archived=true"
        ).json()["data"]["items"]
    ]

    url = "/api/v1/notes/" + duplicate["id"]
    related = "/api/v1/notes/" + first["id"] + "/related"
    for value, revision in [(True, "1"), (False, "2")]:
        row = client.get(url).json()["data"]
        assert row["id"] == duplicate["id"] and row["revision"] == revision
        command = dict(scope(row), operation_id=uid(), expected_revision=revision, value=value)
        saved = client.put(url + "/archive", json=command)
        assert saved.status_code == 200 and saved.headers["X-Operation-Replayed"] == "false"
        assert saved.json()["data"]["id"] == duplicate["id"]
        committed = snapshot(db)
        replay = client.put(url + "/archive", json=command)
        assert replay.status_code == 200 and replay.headers["X-Operation-Replayed"] == "true"
        assert replay.json()["data"] == saved.json()["data"] and snapshot(db) == committed
        visible = client.get(related).json()["data"]["items"]
        assert (duplicate["id"] in {r["id"] for r in visible}) == (not value)
        included = client.get(related + "?include_archived=true").json()["data"]["items"]
        assert any(r["id"] == duplicate["id"] and r["archived"] == value for r in included)
    restored = client.get(url).json()["data"]
    assert restored["revision"] == "3" and restored["archived_at"] is None
    assert restored["folder_id"] == duplicate["folder_id"] and restored["markdown"] == first["markdown"]


def test_related_keeps_rank_ties_and_validates_matches_outside_the_eight_rows(client, db):
    from app.modules.catalog.schema import folders

    root = next(
        s["root_folder_id"]
        for s in client.get("/api/v1/bootstrap").json()["data"]["sections"]
        if s["code"] == "work"
    )
    parent = post(client, "/folders", parent_id=root, name="原件").json()["data"]["id"]
    child = post(client, "/folders", parent_id=parent, name="子目录").json()["data"]["id"]
    text = "数据库连接池 timeout 日志检查，备份与恢复。" * 24
    first = post(client, "/notes", title="连接池", markdown=text).json()["data"]
    ids = sorted(
        post(client, "/notes", title="案例", markdown=text, folder_id=root).json()["data"]["id"]
        for _ in range(10)
    )
    url = "/api/v1/notes/" + first["id"] + "/related"
    data = client.get(url).json()["data"]
    assert data["source_revision"] == "1" and data["method"] == "lexical"
    assert [r["id"] for r in data["items"]] == ids[:8]
    assert all(r["duplicate"] and "rank" not in r and len(r["excerpt"]) <= 400
               for r in data["items"])
    # Invalid folders of lower-ranked matches must still interrupt the read.
    # A non-match in such a folder must not block otherwise valid results.
    other = post(client, "/notes", title="连接池", markdown="timeout 日志", folder_id=child).json()["data"]
    assert client.get(url).json()["data"] == data
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == parent).values(state="trashed"))
    rejected = client.get(url)
    assert rejected.status_code == 410 and rejected.json()["error"]["code"] == "NOTE_DELETED"
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == other["id"]).values(
            title="unrelated", markdown="garden"
        ))
    assert client.get(url).json()["data"] == data


def test_related_keeps_cross_line_words_and_short_duplicate_cutoff(client, sql_calls):
    from api_client import get

    def make(title, markdown):
        return post(client, "/notes", title=title, markdown=markdown).json()["data"]["id"]

    def related(nid):
        return get(client, "/api/v1/notes/" + nid + "/related")["items"]

    small = make("a", "a" * 19)
    make("b", "a" * 19)
    enough = make("c", "a" * 20)
    duplicate = make("d", "  " + "a" * 20 + "\n")
    [match] = related(enough)
    assert match["id"] == duplicate and match["duplicate"]
    source = make("会议；数据", "")
    # 共同词语可跨标题与正文，单项评分不可跨行。
    hit = make("会 议 会 议 数", "\u3000\n 据")
    make("会议数", "据")
    [row] = related(source)
    assert row["id"] == hit and row["reason"] == "共同词语：会议、数据"
    english = make("缓存；数据库；超时", "")
    alias = make("database timeout", "")
    [row] = related(english)
    assert row["id"] == alias and row["reason"] == "共同词语：database、timeout"
    sql_calls.clear()
    assert related(small) == []
    assert sum("notes.markdown" in q for q in sql_calls) == 1


def test_related_fetches_only_result_paths_and_excerpts(client, sql_calls, monkeypatch):
    from app.modules.ai import retrieval

    text = "数据库 connection pool 已备份并记录日志，timeout。"
    source = post(client, "/notes", title="数据库", markdown=text).json()["data"]
    url = "/api/v1/notes/" + source["id"] + "/related"
    excerpts = []
    original = retrieval.excerpt

    def track(*args):
        excerpts.append(args[0])
        return original(*args)

    monkeypatch.setattr(retrieval, "excerpt", track)
    for count in (1, 15):
        for i in range(count):
            post(client, "/notes", title=f"样本 {i}", markdown=text)
        sql_calls.clear()
        excerpts.clear()
        items = client.get(url).json()["data"]["items"]
        assert len(excerpts) == len(items) == min(count, 8)
        assert len(sql_calls) <= 6


def test_agent_adds_note_evidence_without_overwriting_pdf_pages(client, db, monkeypatch):
    enable(client)
    note, aid, p = setup_pdf(client, db)
    with db.engine.begin() as conn:
        conn.execute(
            update(providers)
            .where(providers.c.id == p["id"])
            .values(parameters_json={"agent_mode": True})
        )
    answers = iter(
        [
            {"action": "search_notes", "query": "MySQL"},
            {"action": "read_note", "note_id": note["id"], "query": "MySQL"},
            {
                "action": "final",
                "result": {
                    "answer": "PDF and note are distinct [E1] [E3]",
                    "citations": ["E1", "E3"],
                },
            },
        ]
    )
    monkeypatch.setattr(service, "invoke", lambda *args: next(answers))
    r = confirmed_post(
        client,
        "/ai/questions",
        question="MySQL timeout",
        provider_id=p["id"],
        scope={"kind": "selected_notes", "note_ids": [note["id"]], "pdf_asset_ids": [aid], "pdf_pages": {aid: [2, 1]}},
    ).json()["data"]
    drain(db)
    result = client.get("/api/v1/ai/requests/" + r["request_id"]).json()["data"]
    assert result["state"] == "completed"
    assert [(e["evidence_id"], e["source_kind"]) for e in result["evidence"]] == [
        ("E1", "note"),
        ("E2", "pdf"),
        ("E3", "pdf"),
    ]


def test_selected_notes_are_read_for_general_summary_and_keep_record_dates(client, db, monkeypatch):
    enable(client)
    first = post(client, "/notes", title="第一份", markdown="只保留当前方案，不扩大范围。").json()[
        "data"
    ]
    second = post(
        client, "/notes", title="第二份", markdown="此前方案已经放弃，原因尚待核对。"
    ).json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    seen = []

    def invoke(provider, secret, messages, kind):
        import json

        seen.extend(json.loads(messages[-1]["content"])["evidence"])
        return {"answer": "两份资料的方案不同 [E1] [E2]", "citations": ["E1", "E2"]}

    monkeypatch.setattr(service, "invoke", invoke)
    r = confirmed_post(
        client,
        "/ai/questions",
        question="总结这些资料",
        provider_id=p["id"],
        scope={"kind": "selected_notes", "note_ids": [first["id"], second["id"]]},
    ).json()["data"]
    drain(db)
    assert len(seen) == 2 and all(
        e["metadata_json"]["created_at"] and e["metadata_json"]["updated_at"] for e in seen
    )
    result = client.get("/api/v1/ai/requests/" + r["request_id"]).json()["data"]
    assert result["state"] == "completed"


def test_distinct_actions_from_same_sentence_are_not_collapsed(client, db, monkeypatch):
    enable(client)
    quote = "需要核对日志，并整理排查结果。"
    note = post(client, "/notes", title="行动", markdown=quote).json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "两项行动",
            "keywords": [],
            "tag_suggestions": [],
            "folder_candidates": [],
            "action_items": [
                {"title": "核对日志", "quote": quote},
                {"title": "整理排查结果", "quote": quote},
            ],
        },
    )
    r = confirmed_post(
        client, "/ai/analyses", note_id=note["id"], source_revision="1", provider_id=p["id"]
    ).json()["data"]
    drain(db)
    one = post(client, f"/ai/requests/{r['request_id']}/actions", kind="task", item_index=0).json()[
        "data"
    ]
    two = post(client, f"/ai/requests/{r['request_id']}/actions", kind="task", item_index=1).json()[
        "data"
    ]
    assert one["id"] != two["id"]
    assert len(client.get("/api/v1/tasks").json()["data"]["items"]) == 2

    from app.core.types import digest

    path = f"/ai/requests/{r['request_id']}/actions"
    rejected = post(client, path, kind="task", item_index=2)
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "INVALID_INPUT"
    rows = client.get("/api/v1" + path).json()["data"]["items"]
    with db.engine.connect() as conn:
        refs = sorted((c.source_kind, c.source_id or c.note_id or "", c.content_hash)
                      for c in conn.execute(select(citations).where(citations.c.request_id == r["request_id"])))
    assert [(row["entity_id"], row["action_key"]) for row in sorted(rows, key=lambda row: row["item_index"])] == [
        (one["id"], digest(["task", refs, quote, "核对日志"])),
        (two["id"], digest(["task", refs, quote, "整理排查结果"])),
    ]
    assert {row["item_index"] for row in rows} == {0, 1}
    missing = client.get(f"/api/v1/ai/requests/{uid()}/actions")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"


def test_uncited_answer_cannot_be_saved_as_sourced_note(client, db, monkeypatch):
    enable(client)
    note = post(client, "/notes", title="资料", markdown="真实资料").json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    monkeypatch.setattr(
        service, "invoke", lambda *args: {"answer": "没有可引用结论", "citations": []}
    )
    r = confirmed_post(
        client,
        "/ai/questions",
        question="总结",
        provider_id=p["id"],
        scope={"kind": "selected_notes", "note_ids": [note["id"]]},
    ).json()["data"]
    drain(db)
    response = post(client, f"/ai/requests/{r['request_id']}/actions", kind="note", title="无来源")
    assert response.status_code == 422 and response.json()["error"]["code"] == "NO_EVIDENCE"


def test_pdf_glyph_spacing_does_not_hide_chinese_search_terms():
    from app.modules.ai.retrieval import score, terms

    assert score("需要核对慢查询日 志 。", terms("日志")) > 0
    assert score("数据库备\n份与恢复", terms("备份")) > 0
    assert score("timeout logs", terms("连接池")) == 0


def test_legacy_conversation_can_resume_without_widening_current_scope(client, db, monkeypatch):
    enable(client)
    from app.modules.ai.schema import requests

    note = post(client, "/notes", title="历史资料", markdown="用户已经保存的正文").json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    scope = {"kind": "selected_notes", "note_ids": [note["id"]]}
    first = confirmed_post(client, "/ai/questions", question="总结", provider_id=p["id"], scope=scope).json()[
        "data"
    ]
    drain(db)
    with db.engine.begin() as conn:
        conn.execute(
            update(requests)
            .where(requests.c.id == first["request_id"])
            .values(scope_json=scope, scope_hash="a" * 64)
        )
    seen = []

    def invoke(p, secret, messages, kind):
        seen.extend(messages)
        return {"answer": "继续回答 [E1]", "citations": ["E1"]}

    monkeypatch.setattr(service, "invoke", invoke)
    second = confirmed_post(
        client,
        "/ai/questions",
        question="继续",
        provider_id=p["id"],
        session_id=first["session_id"],
        scope=scope,
    )
    assert second.status_code == 202
    drain(db)
    assert any(m["role"] == "assistant" and "模拟回答" in m["content"] for m in seen)
    # A different data scope still needs an explicit new topic.
    denied = confirmed_post(
        client,
        "/ai/questions",
        question="扩大范围",
        provider_id=p["id"],
        session_id=first["session_id"],
        scope={"kind": "all"},
    )
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "SCOPE_CHANGED"
