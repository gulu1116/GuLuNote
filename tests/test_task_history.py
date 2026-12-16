from contextlib import nullcontext
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import update, select, delete

from app.main import create_app
from app.modules.ai.schema import citations, requests
from app.worker.queue import claim
from test_notes import post
from test_readable_history import enable, send, rotate, bootstrap, drain
from test_object_fields import command

API = "/api/v1/"


def exercise(client, db, mapped):
    enable(client)
    provider = post(client, "/providers", display_name="mock", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=n, markdown="original").json()["data"]["id"] for n in "AB"]
    task, other = [post(client, "/tasks", title="same", description="body\n说明：line",
                        note_ids=notes).json()["data"] for _ in range(2)]
    # Both tasks are accessible in the same scope. Only one was cited.
    scope = dict(kind="selected_notes", note_ids=notes, include_tasks=True)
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
    enable(client, False)
    epoch = rotate(db) if mapped else client.epoch
    with (TestClient(create_app(db.config, management=True)) if mapped else nullcontext(client)) as current, \
            patch("app.modules.ai.service.invoke") as spy:
        current.epoch = epoch
        current.headers["x-csrf-token"] = bootstrap(current)["csrf_token"]
        read = lambda url: current.get(url).json()["data"]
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
