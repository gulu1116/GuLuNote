from contextlib import contextmanager, nullcontext
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import update, select, delete

from app.main import create_app
from app.modules.ai.schema import citations, requests
from app.worker.queue import claim
from api_client import bootstrap, command, post
from ai_commands import enable, send
from library_state import drain, rotate

API = "/api/v1/"


@contextmanager
def offline_reader(client, db, mapped):
    enable(client, False)
    epoch = rotate(db) if mapped else client.epoch
    with (TestClient(create_app(db.config, management=True)) if mapped else nullcontext(client)) as current, \
            patch("app.modules.ai.service.invoke") as spy:
        current.epoch = epoch
        current.headers["x-csrf-token"] = bootstrap(current)["csrf_token"]

        def read(url):
            return current.get(url).json()["data"]

        yield current, read, spy


def selected(notes, task):
    return dict(kind="selected_notes", note_ids=notes, include_tasks=True, task_ids=[task["id"]])


def exercise(client, db, mapped):
    enable(client)
    provider = post(client, "/providers", display_name="mock", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=n, markdown="original").json()["data"]["id"] for n in "AB"]
    task, other = [post(client, "/tasks", title="same", description="body\n说明：line",
                        note_ids=notes).json()["data"] for _ in range(2)]
    # Both tasks are accessible in the same scope. Only one was cited.
    scope = selected(notes, task)
    req = send(client, "/ai/questions", provider_id=provider["id"], scope=scope, question="body")
    rid = req["request_id"]
    path = API + "ai/requests/" + rid
    before = client.get(path).json()["data"]
    evidence, = [e for e in before["evidence"] if e["source_id"] == task["id"]]
    with patch("app.modules.ai.service.invoke", return_value={
        "answer": "summary", "citations": [evidence["evidence_id"]]
    }) as transport:
        drain(db)
        assert transport.call_count == 1
    evidence, = [e for e in client.get(path).json()["data"]["evidence"] if e["source_id"] == task["id"]]
    assert evidence["state"] == "active" and "body" in evidence["excerpt"]
    assert post(client, "/ai/requests/"+rid+"/actions", kind="note", title="summary").status_code == 200
    card, = client.get(API+"ai/cards?include_summary=true").json()["data"]["items"]
    detail = API+"ai/cards/"+card["id"]
    with offline_reader(client, db, mapped) as (current, read, spy):
        task_path = API+"tasks/"+task["id"]

        def amend(**values):
            result = current.patch(task_path, json=command(read(task_path), **values))
            assert result.status_code == 200, result.text
            return result.json()["data"]

        def check(state):
            view = read(detail)
            assert view["state"] == state, view
            source, = view["sources"]
            assert source["id"] == task["id"] != other["id"]
            assert source["excerpt"] == ("" if state == "missing" else evidence["excerpt"])
            citation, = [e for e in read(path)["evidence"] if e["source_id"] == task["id"]]
            assert citation["excerpt"] == (evidence["excerpt"] if state == "current" else "")
            assert citation["state"] == ("active" if state == "current" else "unavailable")

        check("current")
        for key in ["remark", "next_step"]:
            row = amend(fields={key: "my property"})
            assert row["note_ids"] == sorted(notes) and row["description"] == task["description"]
            for note in notes:
                assert row["id"] in [t["id"] for t in read(API+"tasks?note_id="+note)["items"]]
            check("current")
        with db.engine.begin() as conn:
            conn.execute(update(citations).where(citations.c.request_id == rid,
                citations.c.source_id == task["id"]).values(source_revision=0))
        check("missing")
        with db.engine.begin() as conn:
            conn.execute(update(citations).where(citations.c.request_id == rid,
                citations.c.source_id == task["id"]).values(source_revision=int(evidence["source_revision"])))
        check("current")
        with db.engine.begin() as conn:
            original = conn.execute(select(citations).where(citations.c.request_id == rid,
                citations.c.source_id == task["id"])).mappings().one()
            conn.execute(citations.insert().values({**original, "evidence_id": "E99"}))
        ambiguous = read(detail)
        assert ambiguous["state"] == "missing" and not ambiguous["sources"][0]["excerpt"]
        assert not any(e["excerpt"] for e in read(path)["evidence"] if e["source_id"] == task["id"])
        with db.engine.begin() as conn:
            conn.execute(delete(citations).where(citations.c.request_id == rid,
                citations.c.evidence_id == "E99"))
        amend(fields={"description": "different"})
        check("changed")
        amend(remove_note_ids=notes)
        check("missing")
        assert claim(db) is None
        enable(current)
        assert claim(db) is None and not spy.called
        with db.engine.begin() as conn:
            conn.execute(update(requests).where(requests.c.id == rid).values(library_id=other["id"]))
        assert current.get(path).status_code == 404
        assert current.get(detail).status_code == 404


def test_local_task_history(client, db):
    exercise(client, db, False)


def test_mapped_task_history(client, db):
    exercise(client, db, True)


def boundary(client, db, mapped):
    from types import SimpleNamespace
    import pytest
    from app.core.errors import Problem
    from app.modules.ai import sources

    enable(client)
    provider = post(client, "/providers", display_name="mock", kind="mock").json()["data"]
    samples = []
    for length in (1999, 2000, 2001, 2004):
        description = "😀\n" + "文" * (length-3) + "尾"
        assert len(description) == length
        note = post(client, "/notes", title="same", markdown="source").json()["data"]["id"]
        task = post(client, "/tasks", title="same", description=description, note_ids=[note]).json()["data"]
        rid = send(client, "/ai/questions", provider_id=provider["id"],
                   scope=selected([note], task), question="text")["request_id"]
        with patch("app.modules.ai.service.invoke", return_value={"answer": "summary", "citations": ["E2"]}):
            drain(db)
        result = post(client, "/ai/requests/"+rid+"/actions", kind="note", title="summary")
        assert result.status_code == 200, result.text
        card, = client.get(API+"ai/cards?include_summary=true&request_id="+rid).json()["data"]["items"]
        samples.append((length, description, task["id"], rid, card["id"]))
    with offline_reader(client, db, mapped) as (current, read, spy):
        for length, original, tid, rid, card in samples:
            path = API+"tasks/"+tid
            base = read(path)
            assert base["description"] == original

            def check(expected):
                view = read(API+"ai/cards/"+card)
                source, = view["sources"]
                assert source["id"] == tid and view["state"] == expected, (length, expected, view["state"])
                turn = read(API+"ai/requests/"+rid)
                citation, = [e for e in turn["evidence"] if e["source_kind"] == "task"]
                assert citation["source_id"] == tid
                assert citation["state"] == ("active" if expected == "current" else "unavailable")
                if expected == "current":
                    assert citation["excerpt"] == source["excerpt"] and source["excerpt"].endswith(original[:2000])
                else:
                    assert not citation["excerpt"]
                    assert bool(source["excerpt"]) == (expected == "changed")

            def change(**fields):
                response = current.patch(path, json=command(read(path), fields=fields))
                assert response.status_code == 200, response.text

            check("current")
            change(remark="remark")
            check("current")
            change(next_step="next")
            check("current")
            assert current.patch(path, json=command(base, fields={"remark": "stale"})).status_code == 409
            with db.engine.connect() as conn:
                request = conn.execute(select(requests).where(requests.c.id == rid)).mappings().one()
                source = conn.execute(select(citations).where(
                    citations.c.request_id == rid, citations.c.source_kind == "task")).mappings().one()
                with pytest.raises(Problem, match="来源内容"):
                    sources.validate(SimpleNamespace(conn=conn, lid=request["library_id"]), request, [source])

            for changed in (original + ("12345" if length == 2004 else "123456789"),
                            original[:-1] + "改", original[:-1]):
                change(description=changed)
                check("changed" if length <= 2000 else "missing")
                change(description=original)
                check("current")
            with db.engine.begin() as conn:
                conn.execute(update(citations).where(citations.c.request_id == rid,
                    citations.c.source_kind == "task").values(content_hash="0"*64))
            check("missing")
        assert claim(db) is None
        enable(current)
        assert claim(db) is None and not spy.called


def test_local_boundary(client, db):
    boundary(client, db, False)


def test_mapped_boundary(client, db):
    boundary(client, db, True)


def test_task_grants_never_cross_requests_on_one_page(client, db, sql_calls):
    from app.core.types import uid
    from app.modules.ai.history import snapshots
    from app.modules.ai.schema import knowledge_cards as cards
    from ai_commands import add_history

    enable(client)
    pid = post(client, "/providers", display_name="mock", kind="mock").json()["data"]["id"]
    note, other = [post(client, "/notes", title=t).json()["data"]["id"] for t in "AB"]
    tid = post(client, "/tasks", title="任务原文", note_ids=[note]).json()["data"]["id"]
    scope = dict(kind="selected_objects", task_ids=[tid], include_tasks=True)
    rid = send(client, "/ai/questions", provider_id=pid, scope=scope, question="任务")["request_id"]
    url = "/ai/requests/" + rid
    item, = client.get(API + url[1:]).json()["data"]["evidence"]
    with patch("app.modules.ai.service.invoke", return_value={
        "answer": "概要", "citations": [item["evidence_id"]]
    }):
        drain(db)
    assert post(client, url + "/actions", kind="note").status_code == 200
    with db.engine.begin() as conn:
        req = conn.execute(select(requests).where(requests.c.id == rid)).mappings().one()
        card = conn.execute(select(cards).where(cards.c.request_id == rid)).mappings().one()
        source = conn.execute(select(citations).where(citations.c.request_id == rid)).mappings().one()
        linked = dict(kind="selected_notes", include_tasks=True)
        copies = [
            dict(req, id=uid()),
            dict(req, id=uid(), result_json=dict(answer="未引用", citations=[])),
            dict(req, id=uid(), scope_json=dict(scope, task_ids=[uid()])),
            dict(req, id=uid(), scope_json=dict(scope, note_ids=[uid()])),
            dict(req, id=uid(), scope_json=dict(linked, note_ids=[note])),
            dict(req, id=uid(), scope_json=dict(linked, note_ids=[other])),
            dict(req, id=uid(), scope_json=dict(scope, task_ids=[], note_ids=[note])),
        ]
        add_history(conn, copies)
        ids = [r["id"] for r in copies]
        conn.execute(cards.insert(), [dict(card, id=uid(), request_id=i) for i in ids])
        conn.execute(citations.insert(), [dict(source, request_id=i) for i in ids])

    sql_calls.clear()
    listing = client.get(API + "ai/cards?include_summary=true").json()["data"]["items"]
    assert len(listing) == 8
    assert {c["request_id"] for c in listing if c["state"] == "current"} == {rid, ids[0], ids[4]}
    for c in listing:
        if c["state"] != "current":
            assert c["state"] == "missing" and c["sources"][0]["excerpt"] == ""
    costs = [sum("FROM " + table + " " in q for q in sql_calls if q.startswith("SELECT"))
             for table in ("ai_citations", "tasks")]
    with db.read_library(snapshot=True) as (conn, lib):
        history = list(snapshots(conn, lib, [rid, *ids]))
    assert {h["id"] for h in history if h["evidence"][0]["state"] == "active"} == {
        rid, ids[0], ids[1], ids[4],
    }
    assert costs == [1, 3]


def test_mixed_task_citations_redact_only_the_unverifiable_items(client, db):
    from app.modules.tasks.schema import tasks

    enable(client)
    provider = post(client, "/providers", display_name="mock", kind="mock").json()["data"]
    ids = [post(client, "/tasks", title=f"同组{i}", description=f"内容{i}").json()["data"]["id"]
           for i in range(4)]
    scope = dict(kind="selected_objects", task_ids=ids, include_tasks=True)
    rid = send(client, "/ai/questions", provider_id=provider["id"], scope=scope, question="同组")["request_id"]
    path = API + "ai/requests/" + rid
    before = client.get(path).json()["data"]["evidence"]
    assert {e["source_id"] for e in before} == set(ids)
    with patch("app.modules.ai.service.invoke", return_value={
        "answer": "同组", "citations": [e["evidence_id"] for e in before]
    }):
        drain(db)
    assert post(client, "/ai/requests/" + rid + "/actions", kind="note").status_code == 200
    card, = client.get(API + "ai/cards?include_summary=true").json()["data"]["items"]
    assert card["state"] == "current"
    with db.engine.begin() as conn:
        duplicate = conn.execute(select(citations).where(
            citations.c.request_id == rid, citations.c.source_id == ids[0])).mappings().one()
        conn.execute(citations.insert().values(**dict(duplicate, evidence_id="E99", state="deleted")))
        conn.execute(update(tasks).where(tasks.c.id == ids[1]).values(revision=2, title="内容改变"))
        conn.execute(update(requests).where(requests.c.id == rid).values(scope_json=dict(scope, task_ids=ids[:2] + ids[3:])))
    current = client.get(API + "ai/cards/" + card["id"]).json()["data"]
    assert current["state"] == "missing"
    assert {e["id"]: e["status"] for e in current["sources"]} == dict(
        zip(ids, ("missing", "changed", "missing", "current"), strict=True))
    evidence = client.get(path).json()["data"]["evidence"]
    assert len(evidence) == 5
    assert {e["source_id"] for e in evidence if e["state"] == "active"} == {ids[3]}
    assert all(not e["excerpt"] for e in evidence if e["source_id"] != ids[3])
