from hashlib import sha256
import json
from unittest.mock import patch

import pytest
from sqlalchemy import select, update

from app.core.types import uid
from app.infrastructure.schema import jobs
from app.modules.ai import provider, retrieval, scope
from app.modules.ai.schema import requests
from app.modules.catalog.schema import folders
from app.modules.notes.schema import notes
from app.worker.queue import claim
from app.worker.main import run_once
from api_client import bootstrap, command, post
from settings_commands import batch, preview
from ai_commands import enable, review, send, submit
from library_state import drain, release
from pdf_commands import setup_pdf

API = "/api/v1/ai/"


def question(client):
    enable(client)
    p = post(client, "/providers", display_name="mock", kind="mock").json()["data"]
    n = post(client, "/notes", title="one", markdown="sample text").json()["data"]
    return n, dict(provider_id=p["id"], question="sample",
                   scope=dict(kind="selected_notes", note_ids=[n["id"]]))


def test_ai_section_preview_binds_both_the_section_and_its_root_to_the_library(client, db):
    from app.modules.catalog.schema import sections

    _, data = question(client)
    boot = bootstrap(client)
    lid = boot["library_id"]
    with db.engine.begin() as conn:
        section = conn.execute(select(sections).where(sections.c.library_id == lid)).mappings().first()
        root = conn.execute(select(folders).where(folders.c.id == section["root_folder_id"])).mappings().one()
        other, foreign_root, foreign_section, mixed_section = uid(), uid(), uid(), uid()
        conn.execute(folders.insert().values(dict(root, id=foreign_root, library_id=other,
                                                section_id=foreign_section, name="private section")))
        conn.execute(sections.insert().values(id=foreign_section, library_id=other,
                                              root_folder_id=foreign_root, code=section["code"]))
        conn.execute(sections.insert().values(id=mixed_section, library_id=lid,
                                              root_folder_id=foreign_root, code="mixed"))
    query = dict(data, scope={"kind": "section", "section_id": section["id"], "include_archived": True})
    body, view = review(client, **query)
    assert view["scope_label"] == root["name"] + "（含已归档）"
    for sid in (foreign_section, mixed_section, uid()):
        for archived in (False, True):
            scope = dict(kind="section", section_id=sid, include_archived=archived)
            result = client.post(API+"scope-preview", json=dict(body, operation_id=uid(), scope=scope))
            assert result.status_code == 404
            assert result.json()["error"]["code"] == "NOT_FOUND"
            assert "private section" not in result.text


def test_exact_scope(client, db, sql_calls):
    enable(client)
    n, aid, p = setup_pdf(client, db)
    chosen, other = [post(client, "/tasks", title=t, note_ids=[n["id"]]).json()["data"]
                     for t in ("Chosen", "Excluded")]
    selection = dict(kind="selected_notes", note_ids=[n["id"]], include_tasks=True,
                     task_ids=[chosen["id"]], pdf_asset_ids=[aid], pdf_pages={aid: [2]})
    data = dict(provider_id=p["id"], question="timeout", scope=selection)
    body, view = review(client, **data)
    for k in ("task_ids", "pdf_pages"):
        invalid = dict(body, scope={key: value for key, value in selection.items() if key != k})
        assert client.post(API+"scope-preview", json=invalid).status_code == 422
    assert post(client, "/ai/questions", **data).status_code != 202
    assert claim(db) is None
    result = submit(client, body)
    assert submit(client, body) == result
    assert client.post(API+"questions", json=dict(body, question="other")).status_code == 409
    received = []
    def transport(p, secret, messages, kind):
        received.append(provider.wire(p, messages))
        return dict(answer="old answer", citations=["E2"])
    with patch("app.modules.ai.service.invoke", transport):
        drain(db)
    wire, = received
    assert view["payloads"] == [dict(bytes=len(wire), sha256=sha256(wire).hexdigest(), step=0)]
    assert b"Second page" in wire and b"First page" not in wire
    assert b"Chosen" in wire and b"Excluded" not in wire and other["id"].encode() not in wire
    payload = json.loads(json.loads(wire)["messages"][-1]["content"])
    assert payload["evidence"][0]["path_json"] == view["sources"][0]["path_json"]
    assert payload["context_summary"]["pdf"][0]["selected_pages"] == [2]
    sql_calls.clear()
    _, followup = review(client, **data, session_id=result["session_id"])
    assert followup["history_ids"] == [result["request_id"]]
    assert [sum(f"FROM {table} " in sql for sql in sql_calls) for table in ("tasks", "assets")] == [1, 1]
    pending, _ = review(client, **data)
    queued, _ = review(client, **data)
    waiting = submit(client, queued)
    detached = post(client, f"/notes/{n['id']}/assets/{aid}/detach", expected_revision=n["revision"])
    assert detached.status_code == 200, detached.text
    assert client.post(API+"questions", json=pending).status_code == 410
    with patch("app.modules.ai.service.invoke") as spy:
        assert claim(db) is None and not spy.called
    with db.engine.connect() as conn:
        dispatch, attempt, state = conn.execute(
            select(requests.c.dispatch_state, jobs.c.attempt, jobs.c.state)
            .join(jobs, jobs.c.id == requests.c.job_id)
            .where(requests.c.id == waiting["request_id"])
        ).one()
        assert state == "needs_confirmation"
        assert attempt == 0 and dispatch not in ("intent", "handed_off")
    blocked = client.get(API+"requests/"+waiting["request_id"]).json()["data"]
    assert blocked["state"] == "needs_confirmation"
    old = client.get(API+"requests/"+result["request_id"]).json()["data"]
    assert old["state"] == "completed" and old["result_json"]["answer"] == "old answer"
    pdf, = [e for e in old["evidence"] if e["source_kind"] == "pdf"]
    assert pdf["excerpt"] == "" and pdf["state"] == "unavailable"
    clear = post(client, "/deletion-previews/originals", asset_id=aid).json()["data"]
    release = post(client, "/deletions/originals", asset_id=aid, preview_token=clear["preview_token"])
    assert release.status_code == 200, release.text
    drain(db)
    assert not (db.asset_root / aid / "original").exists()
    gone = client.get(API+"requests/"+result["request_id"]).json()["data"]
    assert gone["state"] == "sources_deleted" and gone["result_json"] is None


def test_weekly_scope_filters_bodies_at_the_library_boundary_but_binds_older_members(
    client, db, monkeypatch, sql_calls
):
    from datetime import datetime, timedelta
    from app.modules import features
    from app.modules.ai import preparation
    from app.modules.tasks import dates

    first, values = question(client)
    older = post(client, "/notes", title="earlier", markdown="sample old").json()["data"]
    instant = datetime(2024, 3, 13, 10)
    monkeypatch.setattr(preparation, "now", lambda: instant)
    with db.read_library() as (conn, lib):
        zone = features.setting(conn, lib, "timezone")
    boundary = dates.midnight(datetime(2024, 3, 11).date(), zone)
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == first["id"]).values(updated_at=boundary))
        conn.execute(update(notes).where(notes.c.id == older["id"]).values(
            updated_at=boundary - timedelta(microseconds=1)
        ))

    values.update(workflow="weekly", scope={"kind": "all"})
    sql_calls.clear()
    body, view = review(client, **values)
    reads = [q for q in sql_calls if "notes.markdown" in q]
    assert [row["note_id"] for row in view["sources"]] == [first["id"]]
    assert [row["id"] for row in view["excluded"]] == [older["id"]]
    values["scope"] = {"kind": "selected_notes", "note_ids": [first["id"], older["id"]]}
    _, explicit = review(client, **values)
    assert explicit["members_digest"] == view["members_digest"]
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == older["id"]).values(revision=2))
    assert client.post(API+"questions", json=body).status_code == 409
    assert len(reads) == 1 and "notes.updated_at >=" in reads[0]


def test_empty_query_terms_keep_explicit_and_recalled_notes_without_a_body_scan(client, db, sql_calls):
    note, values = question(client)
    other = post(client, "/notes", title="two", markdown="another text").json()["data"]
    prompt = "什么？"
    assert not retrieval.terms(prompt)
    _, selected = review(client, **dict(values, question=prompt))
    assert [row["note_id"] for row in selected["sources"]] == [note["id"]]

    values["scope"] = {"kind": "all"}
    sql_calls.clear()
    pending, view = review(client, **dict(values, question=prompt))
    scans = [q for q in sql_calls if "notes.markdown" in q]
    assert not view["sources"]
    assert [row["id"] for row in view["excluded"]] == sorted((note["id"], other["id"]))
    first = submit(client, review(client, **values)[0])
    assert run_once(db)
    followup = dict(values, question=prompt, session_id=first["session_id"])
    sql_calls.clear()
    _, view = review(client, **followup)
    bodies = [q for q in sql_calls if "notes.markdown" in q]
    assert [row["note_id"] for row in view["sources"]] == [note["id"]]
    assert view["history_ids"] == [first["request_id"]]
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == other["id"]).values(revision=2))
    assert client.post(API+"questions", json=pending).status_code == 409
    assert not scans
    assert len(bodies) == 1 and "notes.id IN" in bodies[0]


def test_followup_batches_prior_task_checks_but_excludes_only_the_stale_turn(client, db, sql_calls):
    from app.modules.ai.schema import citations

    note, params = question(client)
    task = post(client, "/tasks", title="sample", note_ids=[note["id"]]).json()["data"]
    params["scope"] = dict(kind="selected_objects", note_ids=[note["id"]],
                           include_tasks=True, task_ids=[task["id"]])
    ids = []
    for _ in range(3):
        result = send(client, "/ai/questions", **params)
        assert run_once(db)
        ids.append(result["request_id"])
        params["session_id"] = result["session_id"]
    with db.engine.begin() as conn:
        conn.execute(update(citations).where(
            citations.c.request_id == ids[1], citations.c.source_kind == "task"
        ).values(content_hash="x" * 64))

    sql_calls.clear()
    _, view = review(client, **params)
    assert view["history_ids"] == [ids[0], ids[2]]
    assert view["excluded"] == [dict(id=ids[1], reason="历史来源无法复核")]
    assert len(view["history"]) == 4
    reads = [sql for sql in sql_calls if "FROM tasks " in sql or "FROM ai_citations " in sql]
    # The current preview needs every selected task. Check each prior hash against those same rows.
    assert [sum(f"FROM {table} " in sql for sql in reads) for table in ("tasks", "ai_citations")] == [1, 1]


def test_preview_ranks_complete_scope_once_and_keeps_ties_and_exclusions(client, db, sql_calls):
    first, data = question(client)
    ids = [first["id"]] + [
        post(client, "/notes", title=str(i), markdown="sample text").json()["data"]["id"]
        for i in range(10)
    ]
    other = post(client, "/notes", title="other", markdown="unrelated").json()["data"]["id"]
    with db.engine.begin() as conn:
        timestamp = conn.scalar(select(notes.c.updated_at).where(notes.c.id == other))
        conn.execute(update(notes).where(notes.c.id.in_(ids)).values(updated_at=timestamp))
    with patch.object(retrieval, "rank", wraps=retrieval.rank) as rank, \
            patch.object(retrieval, "terms", wraps=retrieval.terms) as terms:
        sql_calls.clear()
        body, view = review(client, **dict(data, scope={"kind": "all"}))
    reads = [q for q in sql_calls if "FROM notes " in q and ("notes.content_hash" in q or "notes.markdown" in q)]
    assert len(reads) == 1 and "notes.content_hash" in reads[0] and "notes.markdown" in reads[0]
    assert [e["note_id"] for e in view["sources"]] == sorted(ids)[:8]
    assert [m["id"] for m in view["excluded"]] == sorted([other, *sorted(ids)[8:]])
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == other).values(revision=2))
    assert client.post(API+"questions", json=body).status_code == 409
    assert sorted(c.args[0]["id"] for c in rank.call_args_list) == sorted([other, *ids])
    terms.assert_called_once_with("sample")


def test_unmatched_notes_require_explicit_selection_or_an_unchanged_citation(client, db):
    note, data = question(client)
    second = post(client, "/notes", title="two", markdown="different").json()["data"]
    _, view = review(client, **dict(data, question="absent"))
    assert [e["note_id"] for e in view["sources"]] == [note["id"]]
    data["scope"] = {"kind": "all"}
    _, view = review(client, **dict(data, question="absent"))
    assert not view["sources"]
    first = submit(client, review(client, **data)[0])
    assert run_once(db)
    followup = dict(data, question="different", session_id=first["session_id"])
    _, view = review(client, **followup)
    assert [e["note_id"] for e in view["sources"]] == [second["id"], note["id"]]
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == note["id"]).values(content_hash="0" * 64))
    _, view = review(client, **followup)
    assert [e["note_id"] for e in view["sources"]] == [second["id"]]


def test_preview_checks_explicit_notes_and_reads_contents_once(client, sql_calls):
    _, values = question(client)
    ids = [post(client, "/notes", title=str(i), markdown="sample").json()["data"]["id"]
           for i in range(8)]
    for selection in ("selected_notes", "selected_objects"):
        sql_calls.clear()
        _, view = review(client, **dict(values, scope=dict(kind=selection, note_ids=ids[::-1])))
        assert {s["note_id"] for s in view["sources"]} == set(ids)
        assert sum("FROM notes " in q and "notes.id IN" in q for q in sql_calls) == 1


def test_preview_reads_paths_once_across_folders_and_global_sources(client, sql_calls):
    _, data = question(client)
    root = next(s["root_folder_id"] for s in bootstrap(client)["sections"] if s["code"] == "work")
    expected = {}
    for i in range(11):
        name = f"Part {i}"
        fid = post(client, "/folders", parent_id=root, name=name).json()["data"]["id"]
        n = post(client, "/notes", title=name, markdown="science", folder_id=fid).json()["data"]
        expected[n["id"]] = ["工作", name]
    for selection, size in [({"kind": "folder", "folder_id": root}, 8),
                        ({"kind": "selected_notes", "note_ids": list(expected)[:5]}, 5),
                        ({"kind": "all", "include_global": True}, 11)]:
        sql_calls.clear()
        _, view = review(client, **dict(data, scope=selection, question="science"))
        if selection["kind"] == "folder":
            assert view["scope_label"] == "工作"
        chosen = [e for e in view["sources"] if e["source_kind"] == "note"]
        assert len(chosen) == size
        assert all(e["path_json"] == expected[e["note_id"]] for e in chosen)
        assert sum("ORDER BY folder_closure.depth DESC" in q for q in sql_calls) == 1


def test_preview_checks_missing_folder_only_for_included_notes(client, db):
    note, data = question(client)
    data["scope"] = {"kind": "all"}
    body, _ = review(client, **data)
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == note["id"]).values(folder_id=uid()))
    result = client.post(API+"scope-preview", json=body)
    assert result.status_code == 404
    assert result.json()["error"]["message"] == "目录不存在"
    _, view = review(client, **dict(data, question="unrelated"))
    assert not view["sources"]


def test_changed_scope(client, db):
    note, data = question(client)
    body, _ = review(client, **data)
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == note["folder_id"]).values(name="changed"))
    rejected = client.post(API+"questions", json=body)
    assert rejected.status_code == 409 and rejected.json()["error"]["details"]["changed"]
    enable(client, False)
    enable(client)
    assert client.post(API+"questions", json=body).status_code != 202
    assert claim(db) is None


def test_job_check_leaves_dispatch_content_in_storage_until_handoff(client, db):
    from app.infrastructure.uow import internal
    from app.worker.jobs import fenced

    _, params = question(client)
    send(client, "/ai/questions", **params)
    job = claim(db)
    payload = job["payload_json"]
    assert payload["frozen"]
    brief, rights = internal(db, job["epoch"], lambda tx: fenced(tx, job))
    full, current = internal(db, job["epoch"], lambda tx: fenced(tx, job, with_payload=True))
    assert brief["payload_json"]["feature_version"] == payload["feature_version"]
    assert rights == current and "frozen" not in brief["payload_json"]
    assert "result_json" not in full and full["payload_json"] == payload


def test_preparation_checks_both_the_claimed_job_and_the_locked_job(client, db):
    from app.core.errors import Problem
    from app.modules.ai import service

    _, params = question(client)
    body, _ = review(client, **params)
    sent = submit(client, body)
    job = claim(db)
    changed = {**job["payload_json"], "feature_version": "obsolete"}
    with patch.object(service, "invoke") as transport:
        with pytest.raises(Problem) as stale_claim:
            service.run(db, dict(job, payload_json=changed))
        with db.engine.begin() as conn:
            conn.execute(update(jobs).where(jobs.c.id == job["id"]).values(payload_json=changed))
        with pytest.raises(Problem) as stale_record:
            service.run(db, job)
        transport.assert_not_called()
    for failure in (stale_claim, stale_record):
        assert (failure.value.code, failure.value.status) == ("AUTHORIZATION_CHANGED", 403)
    assert stale_claim.value.message == scope.CHANGED
    assert stale_record.value.message == "Review permissions"
    with db.engine.connect() as conn:
        assert conn.scalar(select(requests.c.state).where(requests.c.id == sent["request_id"])) == "queued"


def test_preview_and_submission_each_authorize_the_current_snapshot(client):
    from app.modules import features

    _, params = question(client)
    with patch.object(features, "read", wraps=features.read) as read:
        body, _ = review(client, **params)
        # The helper first fetches a bootstrap, then submits a distinct preview request.
        assert read.call_count == 2
        read.reset_mock()
        submit(client, body)
        assert read.call_count == 1


def test_codex_probe_and_review_send_only_the_authorized_turn(client, db, monkeypatch):
    from uuid import UUID, uuid5
    from app.modules.ai import codex

    enable(client)
    pid = post(client, "/providers", display_name="local", model="demo", kind="codex").json()["data"]["id"]
    row = post(client, "/notes", title="中文", markdown="sample text").json()["data"]
    seen = []

    def bridge(config, library_id, provider_id, action, _authorize=None, **values):
        assert action == "invoke" and provider_id == pid and library_id == row["library_id"]
        assert values["library_epoch"] == client.epoch and values["model"] == "demo"
        wire = codex.wire(dict(library_id=library_id, provider_id=provider_id, action=action, **values))
        _authorize(wire)
        seen.append((values["request_id"], wire))
        return dict(answer="ok", citations=["E1"] if len(seen) > 1 else [])

    invoke = codex.invoke

    def checked(config, lid, epoch, p, rid, messages, valid, authorize):
        assert valid()
        return invoke(config, lid, epoch, p, rid, messages, valid, authorize)

    monkeypatch.setattr(codex, "call", bridge)
    monkeypatch.setattr(codex, "invoke", checked)
    probe = post(client, f"/providers/{pid}/test", expected_revision="1").json()["data"]
    drain(db)
    client.headers["X-Feature-Version"] = bootstrap(client)["capabilities"]["feature_state"]["version"]
    body, view = review(client, provider_id=pid, question="test",
                        scope=dict(kind="selected_notes", note_ids=[row["id"]]))
    sent = submit(client, body)
    drain(db)
    result = client.get(API + "requests/" + sent["request_id"]).json()["data"]
    assert result["state"] == "completed" and result["result_json"]["answer"] == "ok"
    assert [rid for rid, _ in seen] == [
        str(uuid5(UUID(key), "0")) for key in (probe["job_id"], sent["request_id"])]
    wire = seen[1][1]
    assert b"sample text" not in seen[0][1] and b"sample text" in wire
    assert view["payloads"] == [dict(step=0, bytes=len(wire), sha256=sha256(wire).hexdigest())]


def test_dispatch_checks_permissions_once_per_boundary_and_keeps_distinct_transactions(client, db):
    from app.modules import features

    _, params = question(client)
    body, _ = review(client, **params)
    sent = submit(client, body)
    permit, original = scope.permit, features.read
    reads, boundaries, encodings = [], [], []

    def count(conn, *args, **kwargs):
        reads.append(conn)
        return original(conn, *args, **kwargs)

    def boundary(*args):
        def record(call, *values):
            reads.clear()
            with patch.object(scope, "wire", wraps=scope.wire) as wire:
                result = call(*values)
            boundaries.append(reads.copy())
            # Scope review builds a separate, freshly validated preview.
            encodings.append(sum(c.args[2] is args[3] for c in wire.call_args_list))
            return result

        authorize = record(permit, *args)

        def handoff(*values):
            record(authorize, *values)

        return handoff

    with patch.object(scope, "permit", boundary), patch.object(features, "read", count), patch(
        "app.modules.ai.service.invoke", return_value=dict(answer="answer", citations=["E1"])
    ):
        drain(db)
    result = client.get(API + "requests/" + sent["request_id"]).json()["data"]
    assert result["state"] == "completed" and result["result_json"]["answer"] == "answer"
    assert [len(calls) for calls in boundaries] == [1, 1]
    assert boundaries[0][0] is not boundaries[1][0]
    assert encodings == [1, 1]


@pytest.mark.parametrize("window", ["claim", "intent"])
def test_dispatch_stops_if_session_moves_to_another_library(client, db, window):
    from app.modules.ai.schema import sessions

    _, params = question(client)
    body, _ = review(client, **params)
    sent = submit(client, body)
    original = scope.permit

    def transfer():
        with db.engine.begin() as conn:
            moved = conn.execute(update(sessions).where(
                sessions.c.id == sent["session_id"]
            ).values(library_id=uid()))
            assert moved.rowcount == 1

    def acquire(db):
        job = claim(db)
        if window == "claim":
            transfer()
        return job

    def prepare(*args):
        handoff = original(*args)
        if window == "intent":
            transfer()
        return handoff

    with patch("app.worker.main.claim", acquire), patch.object(scope, "permit", prepare), patch(
        "app.modules.ai.service.invoke", return_value={"answer": "回答", "citations": ["E1"]}
    ) as receiver:
        assert run_once(db)
    receiver.assert_not_called()
    with db.engine.connect() as conn:
        row = conn.execute(select(requests).where(requests.c.id == sent["request_id"])).mappings().one()
        assert row["dispatch_state"] == ("not_sent" if window == "claim" else "intent")
        assert row["result_json"] is None
        work = conn.execute(select(jobs).where(jobs.c.id == sent["job_id"])).mappings().one()
        assert work["state"] == "needs_confirmation"
        assert not any(d.get("handed_off") for d in work["payload_json"].get("dispatch_log", []))


def test_stop_windows(client, db):
    _, data = question(client)
    for window in ("claim", "claimed", "prepared", "intent", "late", "unknown"):
        body, _ = review(client, **data)
        result = submit(client, body)
        handed = []
        original = scope.permit

        def acquire(db):
            job = claim(db)
            if window == "claimed":
                assert job
                enable(client, False)
                enable(client)
            return job

        def permit(*args):
            if window == "prepared":
                enable(client, False)
                enable(client)
            authorize = original(*args)
            if window == "intent":
                enable(client, False)
                enable(client)
            return authorize

        def transport(*args):
            handed.append(True)
            if window == "late":
                enable(client, False)
                enable(client)
            if window == "unknown":
                raise OSError("uncertain")
            return dict(answer="late", citations=["E1"])

        with patch("app.modules.ai.service.invoke", transport), patch.object(scope, "permit", permit):
            if window == "claim":
                enable(client, False)
                enable(client)
            with patch("app.worker.main.claim", acquire):
                run_once(db)
            assert len(handed) == int(window in ("late", "unknown"))
            assert claim(db) is None
            assert submit(client, body) == result
            with db.engine.connect() as conn:
                row = conn.execute(select(requests).where(requests.c.id == result["request_id"])).mappings().one()
                assert row["state"] != "completed" and row["dispatch_state"] != "finished"
                if window == "late":
                    assert row["dispatch_state"] == "late"
                state = conn.scalar(select(jobs.c.state).where(jobs.c.id == result["job_id"]))
                assert state == "needs_confirmation"


def test_selection(client, db):
    note, data = question(client)
    data.update(workflow="rewrite", mode="basic",
                selection=dict(start=0, end=6, quote="sample", source_revision="1"))
    req = send(client, "/ai/questions", **data)
    with patch("app.modules.ai.service.invoke", return_value=dict(
        answer="rewrite", replacement="new", citations=["E1"]
    )) as transport:
        drain(db)
        assert "sample text" not in str(transport.call_args)
    item = client.get(API+"requests/"+req["request_id"]).json()["data"]
    assert item["state"] == "completed", item
    origin = item["apply_origin"]
    body = dict(request_id=item["id"], expected_revision="1", action="replace",
                library_id=note["library_id"], authorization_version=origin["authorization_version"])
    assert post(client, "/ai/selection/apply", **body).status_code == 409
    assert post(client, "/ai/selection/apply", **body, edit_token=origin["edit_token"]).status_code == 200
    assert client.get("/api/v1/notes/"+note["id"]).json()["data"]["markdown"] == "new text"


def test_transport_boundary(client, db):
    import httpx
    from app.modules.ai.schema import providers

    enable(client)
    n, aid, p = setup_pdf(client, db)
    with db.engine.begin() as conn:
        conn.execute(update(providers).where(providers.c.id == p["id"]).values(
            kind="openai_compatible_chat_completions", model="synthetic",
            endpoint="https://receiver.invalid"))
    data = dict(provider_id=p["id"], question="timeout", scope=dict(
        kind="selected_notes", note_ids=[n["id"]], pdf_asset_ids=[aid], pdf_pages={aid: [2]}))
    original = scope.permit
    for window in ("success", "unknown", "extra", "detach"):
        body, view = review(client, **data)
        sent = submit(client, body)
        received = []

        def receiver(request):
            received.append(request.content)
            assert request.url.path == "/chat/completions"
            if window == "unknown":
                raise httpx.ReadTimeout("lost")
            result = dict(answer="response", citations=["E2"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

        observed = []

        def boundary(*args):
            authorize = original(*args)
            if window == "detach":
                # A separate connection must see the committed intent before detachment.
                with db.engine.connect() as conn:
                    dispatch, attempt = conn.execute(
                        select(requests.c.dispatch_state, jobs.c.attempt)
                        .join(jobs, jobs.c.id == requests.c.job_id)
                        .where(requests.c.id == sent["request_id"])
                    ).one()
                    observed.append((dispatch, attempt))
                response = post(client, f"/notes/{n['id']}/assets/{aid}/detach", expected_revision=n["revision"])
                assert response.status_code == 200, response.text
            return authorize

        def invoke(p, key, messages, kind):
            if window == "extra":
                messages = messages + [{"role": "user", "content": "unexpected"}]
            return provider.invoke(p, key, messages, kind, transport=httpx.MockTransport(receiver))

        with patch.object(scope, "permit", boundary), patch("app.modules.ai.service.invoke", invoke):
            drain(db)
            assert claim(db) is None
        item = client.get(API+"requests/"+sent["request_id"]).json()["data"]
        if window == "detach":
            assert observed == [("intent", 1)]
            with db.engine.connect() as conn:
                state = conn.execute(
                    select(jobs.c.state).join(requests, requests.c.job_id == jobs.c.id)
                    .where(requests.c.id == sent["request_id"])
                ).scalar_one()
                assert state == "needs_confirmation"
        assert len(received) == int(window in ("success", "unknown")), item["state"]
        if received:
            wire, = received
            assert view["payloads"] == [dict(step=0, bytes=len(wire), sha256=sha256(wire).hexdigest())]
            assert b"Second page" in wire and b"First page" not in wire and aid.encode() in wire
        assert item["state"] == ("completed" if window == "success" else "needs_confirmation"), item
        assert submit(client, body) == sent
        assert claim(db) is None


def test_task_confirmation(client, db):
    note, data = question(client)
    task = post(client, "/tasks", title="same", note_ids=[note["id"]]).json()["data"]
    data["scope"].update(include_tasks=True, task_ids=[task["id"]])
    path = "/api/v1/tasks/"+task["id"]
    with patch("app.modules.ai.service.invoke", wraps=provider.invoke) as transport:
        for key in ("remark", "next_step"):
            body, _ = review(client, **data)
            queued, _ = review(client, **data)
            submit(client, queued)
            current = client.get(path).json()["data"]
            assert client.patch(path, json=command(current, fields={key: "local"})).status_code == 200
            assert client.post(API+"questions", json=body).status_code == 409
            assert claim(db) is None and not transport.called
        fresh, _ = review(client, **data)
        submit(client, fresh)
        drain(db)
        assert transport.call_count == 1


def test_batch_and_apply(client, db):
    note, data = question(client)
    route = "organization/batches"
    body, view = review(client, route, provider_id=data["provider_id"], note_ids=[note["id"]])
    batch = submit(client, body, route)
    assert submit(client, body, route) == batch
    drain(db)
    item, = client.get(API+route+"/"+batch["id"]).json()["data"]["items"]
    assert item["request_id"] == view["request_id"]
    result = item["result"]
    assert result["state"] == "completed", result
    orig = result["apply_origin"]
    proof = {k: orig[k] for k in ("library_id", "authorization_version", "content_hash", "tree_revision")}
    path = "/ai/analyses/"+item["request_id"]+"/apply"
    proof.update(source_revision=orig["revision"], tag_names=["模拟"])
    assert post(client, path, **proof).status_code == 409
    accepted = post(client, path, edit_token=orig["edit_token"], **proof)
    assert accepted.status_code == 200, accepted.text
    current = client.get("/api/v1/notes/"+note["id"]).json()["data"]
    assert current["tags"] == ["模拟"] and current["markdown"] == "sample text"


def test_explicit_rule(client, db):
    from app.supervisor.inventory import capture, strip_authority

    note, data = question(client)
    check = post(client, "/providers/"+data["provider_id"]+"/test", expected_revision="1")
    assert check.status_code == 200, check.text
    drain(db)
    state = batch(client, preview(client, dict(automation_enabled=True)))["feature_state"]
    assert state["automation"]
    client.headers["X-Feature-Version"] = state["version"]
    rule = post(client, "/ai/organization/rules", provider_id=data["provider_id"],
                name="test", source_folder_id=note["folder_id"], keywords=["included"], enabled=True)
    assert rule.status_code == 200, rule.text
    with patch("app.modules.ai.service.invoke", wraps=provider.invoke) as transport:
        post(client, "/notes", title="other", markdown="excluded")
        post(client, "/notes", title="included", markdown="secret scope")
        with db.engine.begin() as conn:
            job = conn.execute(select(jobs).where(jobs.c.type == "ai_auto_prepare")).mappings().one()
            assert (job["run_after"] - job["created_at"]).total_seconds() >= 14
        release(db)
        drain(db)
        assert transport.call_count == 1
        assert "secret scope" in str(transport.call_args) and "excluded" not in str(transport.call_args)
        with db.engine.begin() as conn:
            _, tables, _ = capture(conn, db.asset_root)
            strip_authority(tables)
            assert not any(r["key"].startswith("rule_scope_") for r in tables["app_settings"])
            assert all("frozen" not in j["payload_json"] for j in tables["jobs"])
        post(client, "/notes", title="included", markdown="pending")
        enable(client, False)
        enable(client)
        release(db)
        drain(db)
        assert transport.call_count == 1


def test_collection_and_history(client, db):
    note, data = question(client)
    collection = post(client, "/ai/collections", name="original", filters={"days": 1}).json()["data"]
    data["scope"].update(collection_id=collection["id"])
    body, view = review(client, **data)
    assert view["collection"]["revision"] == "1"
    assert post(client, "/ai/collections", id=collection["id"], name="current",
                expected_revision="1", filters={"days": 2}).status_code == 200
    assert client.post(API+"questions", json=body).status_code == 409
    first = send(client, "/ai/questions", **data)
    drain(db)
    data.update(session_id=first["session_id"], question="continue")
    pending, view = review(client, **data)
    assert view["history_ids"] == [first["request_id"]]
    post(client, "/notes", title="wider", markdown="not included")
    assert client.post(API+"questions", json=pending).status_code == 409
    assert claim(db) is None


def test_agent_stops_if_the_request_is_no_longer_bound_to_this_job(client, db):
    note, params = question(client)
    body, _ = review(client, mode="agent", **params)
    sent = submit(client, body)

    def reassign(*args):
        with db.engine.begin() as conn:
            conn.execute(update(requests).where(requests.c.id == sent["request_id"]).values(job_id=uid()))
        return dict(action="read_note", note_id=note["id"])

    with patch("app.modules.ai.service.invoke", side_effect=reassign) as transport:
        drain(db)
    assert transport.call_count == 1
    with db.engine.connect() as conn:
        job = conn.execute(select(jobs).where(jobs.c.id == sent["job_id"])).mappings().one()
        assert (job["state"], job["last_error"]) == ("needs_confirmation", "SOURCES_CHANGED")
        assert len(job["payload_json"]["dispatch_log"]) == 1


def test_agent_checks_and_reads_each_use_one_current_request(client, sql_calls):
    from app.modules.ai import agent

    note, params = question(client)
    body, _ = review(client, mode="agent", **params)
    sent = submit(client, body)
    calls = []
    internal = agent.internal

    def inspect(*args, **kwargs):
        sql_calls.clear()
        result = internal(*args, **kwargs)
        calls.append(sum("WHERE ai_requests.id =" in q for q in sql_calls))
        return result

    answers = [dict(action="read_note", note_id=note["id"]), dict(answer="ok", citations=["E1"])]
    with patch.object(agent, "internal", inspect), patch("app.modules.ai.service.invoke", side_effect=answers):
        drain(client.app.state.db)
    result = client.get(API + "requests/" + sent["request_id"]).json()["data"]
    assert result["result_json"]["agent_steps"] == [dict(action="read_note", sources=1)]
    assert calls == [1, 1, 1, 1, 1]


def test_guarded_agent(client, db):
    n, data = question(client)
    other = post(client, "/notes", title="outside", markdown="not allowed").json()["data"]
    data["mode"] = "agent"
    for target in (n, other):
        original, view = review(client, **data)
        submitted = submit(client, original)
        calls = []

        def tools(p, secret, messages, kind):
            calls.append(provider.wire(p, messages))
            if len(calls) == 1:
                return dict(action="read_note", note_id=target["id"])
            return dict(answer="answer", citations=["E1"])

        with patch("app.modules.ai.service.invoke", tools):
            drain(db)
        assert view["payloads"][0]["sha256"] == sha256(calls[0]).hexdigest()
        assert b"not allowed" not in b"".join(calls)
        result = client.get(API+"requests/"+submitted["request_id"]).json()["data"]
        assert len(calls) == (2 if target is n else 1)
        assert (result["state"] == "completed") == (target is n)


def test_reused_analysis(client, db):
    _, data = question(client)
    note = post(client, "/notes", title="long", markdown="A"*12000+"tail").json()["data"]
    request = dict(provider_id=data["provider_id"], note_id=note["id"], source_revision="1")
    body, view = review(client, **request)
    first = submit(client, body, "analyses")
    second = send(client, "/ai/analyses", **request)
    assert first["request_id"] == second["request_id"] and second["reused"]
    calls = []

    def invoke(p, secret, messages, kind):
        calls.append(provider.wire(p, messages))
        return provider.invoke(p, secret, messages, kind)

    with patch("app.modules.ai.service.invoke", invoke):
        drain(db)
    assert len(calls) == 3
    assert [sha256(m).hexdigest() for m in calls[:2]] == [v["sha256"] for v in view["payloads"]]
    assert b"tail" in calls[1] and b"tail" not in calls[0]
    assert client.get(API+"requests/"+first["request_id"]).json()["data"]["state"] == "completed"


def test_receipt_and_late_deletion(client, db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    note, data = question(client)
    body, _ = review(client, **data)
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda _: submit(client, body), range(8)))
    assert all(r == responses[0] for r in responses)
    entered, release = Event(), Event()

    def delayed(*args):
        entered.set()
        assert release.wait(5)
        return dict(answer="delayed response", citations=["E1"])

    with patch("app.modules.ai.service.invoke", delayed), ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_once, db)
        assert entered.wait(5)
        try:
            preview = post(client, "/deletion-previews", target_type="note", target_id=note["id"])
            deletion = post(client, "/deletions", preview_token=preview.json()["data"]["preview_token"])
            assert deletion.status_code == 200, deletion.text
        finally:
            release.set()
        future.result(5)
    drain(db)
    result = client.get(API+"requests/"+responses[0]["request_id"]).json()["data"]
    assert result["state"] == "sources_deleted" and result["result_json"] is None
    assert all(not e["excerpt"] for e in result["evidence"])


def test_history_pages(client, db):
    from datetime import timedelta

    _, data = question(client)
    first = send(client, "/ai/questions", **data)
    drain(db)
    with db.engine.begin() as conn:
        request = dict(conn.execute(select(requests)).mappings().one())
        job = dict(conn.execute(select(jobs).where(jobs.c.id == request["job_id"])).mappings().one())
        additions, owners = [], []
        for i in range(60):
            rid, jid = uid(), uid()
            additions.append(dict(request, id=rid, job_id=jid, question=f"第{i}轮",
                                  created_at=request["created_at"] + timedelta(seconds=i+1)))
            owners.append(dict(job, id=jid, dedupe_key="ai:"+rid,
                               payload_json={"request_id": rid, "workflow": "general"}))
        conn.execute(jobs.insert(), owners)
        conn.execute(requests.insert(), additions)
        conn.execute(requests.insert().values(dict(request, id=uid(), question="unproven")))
    enable(client, False)
    url = API+"history?session_id="+first["session_id"]
    latest = client.get(url).json()["data"]
    older = client.get(url+"&before_id="+latest["next_before"]).json()["data"]
    assert len(latest["items"]) == 50 and latest["items"][-1]["question"] == "第59轮"
    assert len(older["items"]) == 11 and older["items"][0]["id"] == first["request_id"]
    assert older["next_before"] is None
    assert len({i["id"] for i in latest["items"] + older["items"]}) == 61
    assert claim(db) is None


def test_followup_keeps_last_three_turns_and_rechecks_each_source(client, db):
    from app.modules.ai.schema import citations

    _, data = question(client)
    ids = []
    for i in range(4):
        data["question"] = f"sample {i}"
        result = send(client, "/ai/questions", **data)
        drain(db)
        data["session_id"] = result["session_id"]
        ids.append(result["request_id"])
    data["question"] = "sample follow-up"
    _, view = review(client, **data)
    assert view["history_ids"] == ids[1:]
    with db.engine.begin() as conn:
        conn.execute(update(requests).where(requests.c.id == ids[1])
                     .values(scope_json={"kind": "all"}))
        conn.execute(update(citations).where(citations.c.request_id == ids[2])
                     .values(content_hash="0" * 64))
    _, view = review(client, **data)
    assert view["history_ids"] == ids[3:]
    assert view["excluded"] == [
        {"id": ids[1], "reason": "历史范围不一致"},
        {"id": ids[2], "reason": "历史来源无法复核"},
    ]


def test_preview_preserves_target_revision_and_rejects_invalid_empty_flags(client):
    note, values = question(client)
    values.update(target_note_id=note["id"], target_revision=str(note["revision"]))
    body, _ = review(client, **values)
    base = body["scope"]
    for invalid, message in [
        (dict(base, include_tasks=0), "待办范围无效"),
        (dict(base, pdf_asset_ids=False), "每次最多选择 4 份 PDF"),
        (dict(base, task_ids=[{}]), "请逐项选择最多四项任务并重新预览"),
        (dict(kind="selected_objects", task_ids=["short"]), "资料选择无效"),
    ]:
        result = client.post(API + "scope-preview", json=dict(body, scope=invalid))
        assert result.status_code == 422
        assert result.json()["error"]["message"] == message
    repeated = dict(base, note_ids=[note["id"], note["id"]])
    for params, code in [({"scope": repeated}, "SCOPE_CHANGED"),
                         ({"target_revision": "345"}, "REVISION_CONFLICT")]:
        result = client.post(API + "scope-preview", json={**body, **params})
        assert result.status_code == 409 and result.json()["error"]["code"] == code
