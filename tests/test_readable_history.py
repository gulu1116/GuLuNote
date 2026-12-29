from unittest.mock import patch
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.main import create_app
from app.core.types import now, uid
from app.infrastructure.schema import jobs
from app.modules.ai.schema import batches, operations, requests
from app.supervisor.candidate import quarantine, apply_changes
from app.supervisor.inventory import capture
from app.worker.queue import claim
from test_notes import post
from test_workspace import bootstrap
from ai_commands import confirmed_post, enable
from test_knowledge_discovery import drain


def rotate(db):
    from copy import deepcopy
    with db.engine.begin() as conn:
        _, before, _ = capture(conn, db.asset_root)
        after = deepcopy(before)
        epoch = uid()
        quarantine(after, epoch)
        apply_changes(conn, before, after)
        return epoch


def send(client, route, **body):
    result = confirmed_post(client, route, **body)
    assert result.status_code == 202, result.text
    return result.json()["data"]


def test_mapped_history(client, db):
    enable(client)
    lid = bootstrap(client)["library_id"]
    provider = post(client, "/providers", display_name="local", kind="mock").json()["data"]["id"]
    note = post(client, "/notes", title="OriginalTitle", markdown="unique excerpt").json()["data"]
    nid = note["id"]
    question = dict(provider_id=provider, question="same", expected_provider_revision="1",
                    scope=dict(kind="selected_notes", note_ids=[nid]))
    first, other = [send(client, "/ai/questions", **question) for _ in range(2)]
    analysis = send(client, "/ai/analyses", note_id=nid, provider_id=provider, source_revision="1")
    drain(db)
    sid = first["session_id"]
    card = post(client, "/ai/requests/"+first["request_id"]+"/actions",
                kind="note", title="summary").json()["data"]
    assert card
    original = client.get("/api/v1/ai/cards?include_summary=true").json()["data"]["items"][0]
    bid, oid = uid(), uid()
    with db.engine.begin() as conn:
        attrs = dict(library_id=lid, epoch=client.epoch, created_at=now())
        item = dict(note_id=nid, request_id=analysis["request_id"])
        conn.execute(batches.insert().values(**attrs, id=bid, provider_id=provider,
                                             items_json=[dict(item, title=note["title"])]))
        conn.execute(operations.insert().values(**attrs, **item, id=oid, payload_json={},
                                                state="applied"))
    post(client, "/providers", display_name="offline", kind="codex", model="test")
    enable(client, False)
    epoch = rotate(db)
    with (patch("app.modules.ai.service.invoke") as model,
          patch("app.modules.ai.codex.call") as bridge,
          patch("app.modules.ai.provider.list_models") as probe):
        for index in range(2):
            with TestClient(create_app(db.config, management=True)) as current:
                boot = bootstrap(current)
                assert boot["library_epoch"] == epoch
                current.epoch = epoch
                current.headers["x-csrf-token"] = boot["csrf_token"]
                def read(path):
                    result = current.get("/api/v1/"+path)
                    assert result.status_code == 200, result.text
                    return result.json()["data"]

                path = "/api/v1/ai/cards/" + original["id"]
                if not index:
                    assert current.put(path, json=dict(operation_id=uid(), library_epoch=epoch,
                        expected_revision="1", user_notes="annotation")).status_code == 200
                assert read("ai/cards?include_summary=true&q=annotation")["items"][0]["id"] == original["id"]
                assert current.get(path).json()["data"]["payload"]["user_notes"] == "annotation"
                assert nid in str(read("search?q=OriginalTitle"))
                assert {read(f"ai/sessions?limit=1&offset={i}")["items"][0]["id"] for i in range(2)} == {
                    sid, other["session_id"]}
                rename = current.put("/api/v1/ai/sessions/"+sid+"/title", json=dict(
                    operation_id=uid(), library_epoch=epoch, title="renamed"))
                assert rename.status_code == 200, rename.text
                assert [i["id"] for i in read("ai/sessions?q=renamed")["items"]] == [sid]
                turn, = read("ai/history?session_id="+sid)["items"]
                assert turn["id"] == first["request_id"] and turn["evidence"][0]["excerpt"]
                group = read("ai/organization/batches/"+bid)
                assert group["items"][0]["result"]["id"] == analysis["request_id"]
                op, = read("ai/organization/operations")["items"]
                assert op["id"] == oid and not op["can_undo"]
                assert post(current, "/ai/questions", session_id=sid, **question).status_code == 403
                assert not read("ai/connections")["connected"] and not bridge.called
                assert claim(db) is None and not model.called and not probe.called
        with TestClient(create_app(db.config, management=True)) as current:
            current.epoch = epoch
            current.headers["x-csrf-token"] = bootstrap(current)["csrf_token"]
            enable(current)
            reply = send(current, "/ai/questions", session_id=sid, **question)
            assert reply["session_id"] == sid and reply["request_id"] != first["request_id"]
            with db.engine.begin() as conn:
                req = conn.execute(select(requests).where(requests.c.id == reply["request_id"])).mappings().one()
                assert req["epoch"] == epoch
                conn.execute(update(jobs).where(jobs.c.id == first["job_id"]).values(epoch=uid()))
            assert current.get("/api/v1/ai/requests/"+first["request_id"]).status_code == 404
            assert current.get(path).status_code == 404

            history_path = "/api/v1/ai/history?session_id=" + other["session_id"]
            assert current.get(history_path).json()["data"]["items"][0]["evidence"][0]["excerpt"]
            for url in (history_path, "/api/v1/ai/cards?include_summary=true"):
                denied = current.get(url, headers={"host": "invalid.invalid"})
                assert denied.status_code == 403 and denied.json()["error"]["code"] == "INVALID_HOST"
            with db.engine.begin() as conn:
                conn.execute(update(jobs).where(jobs.c.id == other["job_id"]).values(epoch=uid()))
            assert current.get(history_path).json()["data"] == {"items": [], "next_before": None}
            assert current.get("/api/v1/ai/requests/" + other["request_id"]).status_code == 404
            assert len(current.get("/api/v1/ai/history?session_id=" + sid).json()["data"]["items"]) == 1


def test_history_groups_scopes_without_granting_access_to_other_notes(client, db, sql_calls):
    from app.modules.ai.schema import citations

    enable(client)
    pid = post(client, "/providers", display_name="test", kind="mock").json()["data"]["id"]
    ids, notes = [], []
    for i in range(5):
        note = post(client, "/notes", title=f"记录{i}", markdown=f"星空摘录{i}").json()["data"]
        notes.append(note)
        request = send(client, "/ai/questions", provider_id=pid, question="星空",
                       scope=dict(kind="selected_notes", note_ids=[note["id"]]))
        ids.append(request["request_id"])
    drain(db)
    expected = [client.get("/api/v1/ai/requests/" + rid).json()["data"] for rid in ids]

    def read(limit):
        sql_calls.clear()
        result = client.get(f"/api/v1/ai/history?limit={limit}").json()["data"]
        assert len(sql_calls) <= 7
        return result

    assert read(1) == {"items": expected[-1:], "next_before": ids[-1]}
    assert read(5) == {"items": expected, "next_before": None}
    # An otherwise valid, active citation belongs to another request's scope.
    with db.engine.begin() as conn:
        conn.execute(update(citations).where(citations.c.request_id == ids[1]).values(
            note_id=notes[0]["id"], source_id=notes[0]["id"], content_hash=notes[0]["content_hash"]
        ))
    items = read(5)["items"]
    assert items[:1] + items[2:] == expected[:1] + expected[2:]
    invalid, = items[1]["evidence"]
    assert invalid["state"] == "unavailable"
    assert invalid["title"] == invalid["excerpt"] == "" and invalid["path_json"] == []
    assert invalid["metadata_json"] is None
    token = post(client, "/deletion-previews", target_type="note", target_id=notes[2]["id"])
    assert post(client, "/deletions", preview_token=token.json()["data"]["preview_token"]).is_success
    results = client.get("/api/v1/ai/history").json()["data"]["items"]
    assert results[:2] + results[3:] == items[:2] + items[3:]
    assert results[2]["state"] == "sources_deleted"
    assert results[2]["evidence"][0]["excerpt"] == "" and results[2]["result_json"] is None
