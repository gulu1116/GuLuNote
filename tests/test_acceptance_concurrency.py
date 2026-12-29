"""Deterministic barriers for commit ordering and delayed worker publication."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from sqlalchemy import select
from app.core.types import Empty, uid
from app.operations import transact
from app.modules.catalog.schema import closure
from app.worker.main import run_once
from api_client import post
from ai_commands import confirmed_post, enable


def test_runtime_gate_covers_commit_rollback_and_receipt_replay(client, db, monkeypatch):
    from contextlib import contextmanager

    import pytest
    from sqlalchemy import event

    order = []
    shared = db.gate.shared

    @contextmanager
    def observe():
        with shared():
            order.append("acquired")
            try:
                yield
            finally:
                order.append("release")

    monkeypatch.setattr(db.gate, "shared", observe)
    for name in ("begin", "rollback", "commit"):
        event.listen(db.engine, name, lambda conn, name=name: order.append(name))

    key = uid()
    cmd = Empty(operation_id=uid(), library_epoch=client.epoch)

    def write(tx):
        order.append("action")
        tx.change("probe", key, 1)
        return {"id": key}

    def interrupted(tx):
        write(tx)
        raise RuntimeError("interrupted before receipt")

    with pytest.raises(RuntimeError, match="interrupted before receipt"):
        transact(db, cmd, "probe", interrupted)
    assert order == ["acquired", "begin", "action", "rollback", "release"]
    order.clear()
    assert transact(db, cmd, "probe", write).data == {"id": key}
    assert order == ["acquired", "begin", "action", "commit", "release"]
    order.clear()
    assert transact(db, cmd, "probe", interrupted).replayed
    assert order == ["acquired", "begin", "commit", "release"]


def test_change_cursor_never_passes_an_uncommitted_writer(client, db):
    entered, release, started = Event(), Event(), Event()
    first_id, second_id = uid(), uid()

    def first(tx):
        tx.change("probe", first_id, 1)
        entered.set()
        assert release.wait(5)
        return {}

    def second():
        started.set()
        return transact(
            db,
            Empty(operation_id=uid(), library_epoch=client.epoch),
            "second",
            lambda tx: (tx.change("probe", second_id, 1) or {}),
        )

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(
            transact, db, Empty(operation_id=uid(), library_epoch=client.epoch), "first", first
        )
        assert entered.wait(5)
        b = pool.submit(second)
        assert started.wait(5)
        try:
            before = client.get("/api/v1/sync/changes").json()["data"]
            assert before["safe_watermark"] == "0" and before["items"] == []
            assert not b.done()
        finally:
            release.set()
        a.result(5)
        b.result(5)
    after = client.get("/api/v1/sync/changes", params={"cursor": before["next_cursor"]}).json()[
        "data"
    ]
    assert after["safe_watermark"] == "2"
    assert [row["entity_id"] for row in after["items"]] == [first_id, second_id]


def test_concurrent_folder_moves_cannot_form_a_cycle(client, db):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    root = boot["sections"][0]["root_folder_id"]
    a = post(client, "/folders", parent_id=root, name="甲").json()["data"]["id"]
    b = post(client, "/folders", parent_id=root, name="乙").json()["data"]["id"]
    revision = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda pair: post(
                    client,
                    f"/folders/{pair[0]}/move",
                    target_parent_id=pair[1],
                    expected_revision="1",
                    expected_tree_revision=revision,
                ),
                [(a, b), (b, a)],
            )
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    with db.engine.connect() as connection:
        paths = set(
            connection.execute(select(closure.c.ancestor_id, closure.c.descendant_id)).all()
        )
    assert not ((a, b) in paths and (b, a) in paths)


def test_ai_late_response_cannot_republish_deleted_source(client, db, monkeypatch):
    from app.modules.ai import service
    from app.modules.ai.schema import events

    nid = post(client, "/notes", title="延迟来源", markdown="仅用于模拟模型的合成资料").json()[
        "data"
    ]["id"]
    enable(client)
    provider = post(client, "/providers", display_name="模拟竞态", kind="mock").json()["data"]["id"]
    request = confirmed_post(
        client,
        "/ai/questions",
        provider_id=provider,
        question="延迟来源",
        scope={"kind": "selected_notes", "note_ids": [nid]},
    ).json()["data"]["request_id"]
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {"answer": "迟到的合成回答", "citations": ["E1"]}

    monkeypatch.setattr(service, "invoke", delayed)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_once, db)
        assert entered.wait(5)
        try:
            preview = post(client, "/deletion-previews", target_type="note", target_id=nid).json()[
                "data"
            ]
            assert (
                post(client, "/deletions", preview_token=preview["preview_token"]).status_code
                == 200
            )
        finally:
            release.set()
        future.result(5)
    result = client.get(f"/api/v1/ai/requests/{request}").json()["data"]
    assert result["state"] == "sources_deleted" and result["result_json"] is None
    assert all(not e["excerpt"] for e in result["evidence"])
    with db.engine.connect() as connection:
        assert not connection.scalar(
            select(events.c.request_id).where(events.c.request_id == request)
        )
