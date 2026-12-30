from sqlalchemy import select
from app.core.types import uid
from app.modules.ai import service
from app.modules.ai.organization_routes import Batch
from app.modules.ai.schema import operations
from app.worker.main import run_once
from api_client import command, post
from trash_commands import recycle
from ai_commands import application, enable, send
from library_state import snapshot


def prepare(client, db, monkeypatch):
    enable(client)
    note = post(client, "/notes", title="需要整理", markdown="必须保留正文").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    root = next(
        s["root_folder_id"]
        for s in client.get("/api/v1/sections").json()["data"]["items"]
        if s["code"] == "work"
    )
    target = post(client, "/folders", parent_id=root, name="整理目标").json()["data"]
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "总结",
            "keywords": [],
            "tag_suggestions": ["排查"],
            "folder_candidates": [{"folder_id": target["id"], "reason": "主题匹配"}],
        },
    )
    batch = send(
        client, "/ai/organization/batches", note_ids=[note["id"]], provider_id=provider["id"]
    )
    page = client.get("/api/v1/ai/organization/batches").json()["data"]
    assert page["batch_limit"] == Batch.model_json_schema()["properties"]["note_ids"]["maxItems"]
    history = page["items"]
    assert history[0]["first_title"] == note["title"]
    assert history[0]["id"] == batch["id"] and history[0]["count"] == 1
    assert run_once(db)
    current = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]
    result = current["items"][0]["result"]
    fields = application(result)
    applied = post(
        client,
        f"/ai/analyses/{result['id']}/apply",
        folder_id=target["id"],
        tag_names=["排查"],
        **fields,
    ).json()["data"]
    return note, target, applied


def test_organization_history_pages_keep_ties_scope_empty_groups_and_undo(client, db, monkeypatch, sql_calls):
    from datetime import timedelta
    from app.core.types import iso, now
    from app.modules.ai.schema import batches

    note, _, applied = prepare(client, db, monkeypatch)
    stamp = now() + timedelta(days=1)
    keys = sorted(uid() for _ in range(3))
    items = [[{"title": '表格 "甲" 𠮷'}, {"title": "第二篇"}], [], [{"title": ""}]]
    with db.engine.begin() as conn:
        batch = conn.execute(select(batches)).mappings().one()
        op = conn.execute(select(operations)).mappings().one()
        for i, key in enumerate(keys):
            conn.execute(batches.insert().values(dict(batch, id=key, created_at=stamp, items_json=items[i])))
            conn.execute(operations.insert().values(dict(op, id=key, created_at=stamp,
                                                         state="undone" if i == 1 else "applied")))
        for invalid in (dict(library_id=uid()), dict(epoch=uid())):
            for table, row in ((batches, batch), (operations, op)):
                conn.execute(table.insert().values(dict(row, **invalid, id=uid(), created_at=stamp + timedelta(days=1))))

    def page(path, start, **params):
        return client.get("/api/v1/ai/organization/" + path,
                          params=dict(limit=2, offset=start, **params)).json()["data"]

    sql_calls.clear()
    first = page("batches", 0)
    assert first["next_offset"] == 2
    assert first["items"] == [
        dict(id=keys[0], created_at=iso(stamp), count=2, first_title=items[0][0]["title"]),
        dict(id=keys[1], created_at=iso(stamp), count=0, first_title=""),
    ]
    reads = [q for q in sql_calls if "FROM ai_organization_batches" in q]
    second = page("batches", 2)
    assert second["next_offset"] is None
    assert [r["id"] for r in second["items"]] == [keys[2], batch["id"]]
    assert page("batches", 4)["items"] == []
    assert page("operations", 0, note_id=uid()) == {"items": [], "next_offset": None}
    first = page("operations", 0, note_id=note["id"])
    assert first["next_offset"] == 2
    assert [(r["id"], r["can_undo"]) for r in first["items"]] == [(keys[0], True), (keys[1], False)]
    last = page("operations", 2)
    assert last["next_offset"] is None
    assert [r["id"] for r in last["items"]] == [keys[2], applied["operation_id"]]
    assert last["items"][1] == dict(op, can_undo=True, created_at=iso(op["created_at"]))
    assert len(reads) == 1 and "json_length(" in reads[0].lower()


def test_undo_preserves_later_content_and_other_added_tags(client, db, monkeypatch):
    note, target, applied = prepare(client, db, monkeypatch)
    current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    saved = client.put(
        f"/api/v1/notes/{note['id']}/content",
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "writer_id": uid(),
            "client_seq": "1",
            "base_revision": current["revision"],
            "library_id": current["library_id"],
            "edit_token": current["edit_token"],
            "base_content_hash": current["content_hash"],
            "save_kind": "auto",
            "title": current["title"],
            "markdown": "之后编辑的正文",
        },
    )
    assert saved.status_code == 200
    manual = post(client, "/tags", name="手工标签").json()["data"]
    path = f"/api/v1/notes/{note['id']}"
    current = client.get(path).json()["data"]
    added = client.patch(
        path + "/metadata", json=command(current, title="新标题", add_tag_ids=[manual["id"]])
    )
    assert manual["id"] and added.status_code == 200
    assert (
        post(client, f"/ai/organization/operations/{applied['operation_id']}/undo").status_code
        == 200
    )
    actual = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert actual["markdown"] == "之后编辑的正文" and actual["folder_id"] != current["folder_id"]
    assert actual["title"] == "新标题"
    assert actual["tags"] == ["手工标签"]
    with db.engine.connect() as conn:
        assert (
            conn.scalar(
                select(operations.c.state).where(operations.c.id == applied["operation_id"])
            )
            == "reverted"
        )


def test_undo_refuses_to_overwrite_later_move(client, db, monkeypatch):
    note, target, applied = prepare(client, db, monkeypatch)
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")
    other = post(client, "/folders", parent_id=root, name="用户之后的位置").json()["data"]
    original = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert client.patch(
        f"/api/v1/notes/{note['id']}/metadata",
        json=command(original, expected_tree_revision=original["tree_revision"],
                     target_folder_id=other["id"]),
    ).status_code == 200
    response = post(client, f"/ai/organization/operations/{applied['operation_id']}/undo")
    assert response.status_code == 409 and response.json()["error"]["code"] == "UNDO_CONFLICT"
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["folder_id"] == other["id"]


def test_undo_to_inbox_preserves_later_favorite(client, db, monkeypatch):
    note, target, applied = prepare(client, db, monkeypatch)
    path = "/api/v1/notes/" + note["id"]
    current = client.get(path).json()["data"]
    assert client.put(path + "/favorite", json=command(current, value=True)).is_success
    saved = client.get(path).json()["data"]
    assert saved["folder_id"] == target["id"] and saved["is_favorite"]
    assert saved["markdown"] == note["markdown"] and saved["tags"] == ["排查"]
    change = next(item for item in client.get(path + "/structure").json()["data"]["items"]
                  if item["field"] == "folder_id")
    before = snapshot(db)
    ordinary = client.post(path + "/structure/undo", json=command(
        saved, event_id=change["event_id"], field="folder_id",
        expected_tree_revision=saved["tree_revision"],
    ))
    assert ordinary.status_code == 409 and ordinary.json()["error"]["code"] == "FIELD_CHANGED"
    url = f"/ai/organization/operations/{applied['operation_id']}/undo"
    response = post(client, url)
    assert response.status_code == 409 and response.json()["error"]["code"] == "UNDO_CONFLICT"
    assert snapshot(db) == before
    assert client.get(path).json()["data"] == saved
    assert client.put(path + "/favorite", json=command(saved, value=False)).is_success
    assert post(client, url).json()["data"] == {"undone": True, "operation_id": applied["operation_id"]}
    restored = client.get(path).json()["data"]
    assert restored["folder_id"] == note["folder_id"] and not restored["tags"]
    assert restored["markdown"] == saved["markdown"]


def test_analysis_preserves_submitted_ids_and_uses_stored_keys_for_evidence(client, db):
    from app.modules.ai.schema import batches, citations, requests
    from ai_commands import confirmed_post
    from app.infrastructure.schema import jobs

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    first, second, third = [
        post(client, "/notes", title=title, markdown="保留正文").json()["data"] for title in "甲乙丙"
    ]
    single = first["id"] + " "
    selected = [third["id"] + "  ", second["id"]]
    route = "/ai/organization/batches"
    response = confirmed_post(client, "/ai/analyses", note_id=single, provider_id=provider,
                              source_revision=first["revision"])
    assert response.status_code == 202, response.text
    rid = response.json()["data"]["request_id"]
    response = confirmed_post(client, route, note_ids=selected, provider_id=provider)
    assert response.status_code == 202, response.text
    bid = response.json()["data"]["id"]
    with db.engine.connect() as conn:
        items = conn.scalar(select(batches.c.items_json).where(batches.c.id == bid))
        assert [(item["note_id"], item["title"]) for item in items] == list(zip(selected, "丙乙"))
        keys = [rid] + [item["request_id"] for item in items]
        for supplied, key in zip([single, *selected], keys, strict=True):
            scope, payload = conn.execute(select(requests.c.scope_json, jobs.c.payload_json)
                .join(jobs, requests.c.job_id == jobs.c.id).where(requests.c.id == key)).one()
            assert scope["note_ids"] == [supplied]
            assert payload["frozen"]["options"]["note_id"] == supplied
            assert payload["apply_origin"]["id"] == supplied.rstrip(" ")
            note_id = conn.scalar(select(citations.c.note_id).where(citations.c.request_id == key))
            assert note_id == supplied.rstrip(" ")
    for _ in range(3):
        assert run_once(db)
    response = client.get("/api/v1" + route + "/" + bid)
    assert response.status_code == 200, response.text
    summaries = [r["result"] for r in response.json()["data"]["items"]]
    assert [r["apply_origin"]["id"] for r in summaries] == [third["id"], second["id"]]
    for key, source in zip(keys, (first, third, second), strict=True):
        result = client.get("/api/v1/ai/requests/" + key).json()["data"]
        assert result["state"] == "completed" and result["apply_origin"]["id"] == source["id"]
        citation, = result["evidence"]
        assert citation["state"] == "active" and citation["excerpt"] == source["markdown"]


def test_batch_and_note_status_verify_sources_without_copying_the_note_body(client, monkeypatch):
    from app.modules.ai import history

    enable(client)
    text = "保留整篇原文。\n" * 2000
    note = post(client, "/notes", title="长文", markdown=text).json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    batch = send(client, "/ai/organization/batches", note_ids=[note["id"]], provider_id=provider["id"])
    fetch = history.grouped_citations
    read = []

    def capture(*args, **kwargs):
        grouped = fetch(*args, **kwargs)
        read.extend(len(e.get("excerpt") or "") for group in grouped.values() for e in group)
        return grouped

    monkeypatch.setattr(history, "grouped_citations", capture)
    data = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]
    result = data["items"][0]["result"]
    assert "evidence" not in result
    assert client.get(f"/api/v1/notes/{note['id']}/ai-state").json()["data"]["active"] == result
    detail = client.get("/api/v1/ai/requests/" + result["id"]).json()["data"]
    assert detail.pop("evidence")[0]["excerpt"] == text
    assert detail == result
    assert read == [0, 0, len(text)]


def test_batch_rejects_two_spellings_of_one_note_before_enqueuing(client, db):
    from ai_commands import confirmed_post
    from app.modules.ai.schema import batches, requests

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    key = post(client, "/notes", title="整理").json()["data"]["id"]
    response = confirmed_post(client, "/ai/organization/batches", provider_id=provider,
                              note_ids=[key, key + " "])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    with db.engine.connect() as conn:
        assert not conn.scalar(select(batches.c.id))
        assert not conn.scalar(select(requests.c.id))


def test_batch_history_matches_the_same_note_on_reuse_but_rejects_foreign_keys(client, db):
    from sqlalchemy import update
    from app.modules.ai.schema import requests

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    key = post(client, "/notes", title="整理", markdown="正文").json()["data"]["id"]
    route = "/ai/organization/batches"
    ids = [send(client, route, note_ids=[value], provider_id=provider)["id"] for value in (key, key + " ")]
    first, second = ["/api/v1" + route + "/" + bid for bid in ids]
    item, = client.get(first).json()["data"]["items"]
    reused = client.get(second)
    assert reused.status_code == 200
    row, = reused.json()["data"]["items"]
    assert row["note_id"] == key + " " and row["request_id"] == item["request_id"]
    for invalid in ([uid()], [key + "\t"], [key, key], None):
        with db.engine.begin() as conn:
            conn.execute(update(requests).where(requests.c.id == row["request_id"]).values(
                scope_json={"kind": "selected_notes", "note_ids": invalid}
            ))
        assert client.get(second).status_code == 404


def test_deletion_redacts_batch_titles_even_with_padded_note_ids(client, db):
    from app.modules.ai.schema import batches

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    key = post(client, "/notes", title="待删除的私密题目", markdown="正文").json()["data"]["id"]
    other = post(client, "/notes", title="保留的题目", markdown="正文").json()["data"]["id"]
    route = "/ai/organization/batches"
    bid = send(client, route, note_ids=[key + " ", other], provider_id=provider)["id"]
    preview = post(client, "/deletion-previews", target_type="note", target_id=key).json()["data"]
    assert post(client, "/deletions", preview_token=preview["preview_token"]).is_success
    with db.engine.connect() as conn:
        items = conn.scalar(select(batches.c.items_json).where(batches.c.id == bid))
    assert [item["title"] for item in items] == ["已删除笔记", "保留的题目"]
    history = client.get("/api/v1" + route).json()["data"]["items"]
    assert history[0]["first_title"] == "已删除笔记"


def test_batch_mixes_pending_analyses_in_input_order_and_writes_each_table_once(client, db, sql_calls):
    from sqlalchemy import update
    from ai_commands import confirmed_post, review, submit
    from app.infrastructure.schema import jobs
    from app.modules.ai.schema import batches, requests

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    keys = [post(client, "/notes", title=str(i), markdown="资料").json()["data"]["id"] for i in range(8)]
    route = "/ai/organization/batches"

    def items(bid):
        with db.engine.connect() as conn:
            return conn.scalar(select(batches.c.items_json).where(batches.c.id == bid))

    def active():
        with db.engine.connect() as conn:
            return dict(conn.execute(select(requests.c.id, requests.c.job_id)).all())

    previous = send(client, route, provider_id=provider, note_ids=keys[::2])
    reused = {r["note_id"]: r["request_id"] for r in items(previous["id"])}
    expected = list(reversed(keys[:-1]))
    body, _ = review(client, provider_id=provider, note_ids=expected)
    sql_calls.clear()
    batch = submit(client, body, "organization/batches")
    statements = list(sql_calls)
    assert submit(client, body, "organization/batches") == batch
    result = items(batch["id"])
    assert [i["note_id"] for i in result] == expected
    assert all(i["request_id"] == reused[i["note_id"]] for i in result if i["note_id"] in reused)
    before = active()
    assert len(before) == len(expected) and set(before) == {r["request_id"] for r in result}

    # A conflict in the last item must leave no new request or job for the first.
    with db.engine.begin() as conn:
        jid = before[reused[keys[0]]]
        payload = conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == jid))
        conn.execute(update(jobs).where(jobs.c.id == jid).values(
            payload_json={**payload, "feature_version": "stale"}
        ))
    conflict = confirmed_post(client, route, provider_id=provider, note_ids=[keys[-1], keys[0]])
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "ANALYSIS_BUSY"
    assert active() == before
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(jobs.c.id).where(jobs.c.type == "ai_analysis"))) == set(before.values())
    for table in ("jobs", "ai_requests", "ai_citations", "ai_analyses"):
        assert sum(q.startswith(f"INSERT INTO {table} ") for q in statements) == 1
    assert sum("JOIN ai_analyses" in q for q in statements) == 1


def test_organization_batch_rolls_back_every_insert_and_can_retry(client):
    from sqlalchemy import event
    from ai_commands import review, submit
    from app.core.errors import Problem
    from app.infrastructure.schema import heads, jobs, receipts
    from app.modules.ai.schema import requests, citations, analyses, batches

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]["id"]
    keys = [post(client, "/notes", markdown="正文").json()["data"]["id"] for _ in range(3)]
    body, _ = review(client, provider_id=provider, note_ids=keys)
    engine = client.app.state.db.engine
    tables = jobs, requests, citations, analyses, batches, receipts

    def snapshot():
        with engine.connect() as conn:
            return [conn.execute(select(t).order_by(*t.primary_key)).all() for t in (*tables, heads)]

    def stop(conn, cursor, query, *args):
        if query.startswith(f"INSERT INTO {table.name} "):
            raise Problem("INTERRUPTED", "simulate interruption")

    before = snapshot()
    for table in tables:
        event.listen(engine, "after_cursor_execute", stop)
        try:
            response = client.post("/api/v1/ai/organization/batches", json=body)
            assert response.status_code == 409 and response.json()["error"]["code"] == "INTERRUPTED"
        finally:
            event.remove(engine, "after_cursor_execute", stop)
        assert snapshot() == before
    result = submit(client, body, "organization/batches")
    assert submit(client, body, "organization/batches") == result


def test_batch_is_recoverable_and_each_note_can_fail_independently(client, db):
    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=str(i), markdown="资料").json()["data"] for i in range(2)]
    result = send(
        client,
        "/ai/organization/batches",
        note_ids=[n["id"] for n in notes],
        provider_id=provider["id"],
    )
    assert recycle(client, "note", notes[0]["id"], notes[0]["revision"]).status_code == 200
    # A claim that quarantines a stale job returns no work. Poll the next item too.
    for _ in notes:
        run_once(db)
    assert not run_once(db)
    batch = client.get("/api/v1/ai/organization/batches/" + result["id"]).json()["data"]
    assert len(batch["items"]) == 2
    assert [item["note_id"] for item in batch["items"]] == [n["id"] for n in notes]
    assert batch["items"][0]["result"]["state"] == "needs_confirmation"
    assert batch["items"][1]["result"]["state"] == "completed"
    assert all(item["draft"] is None for item in batch["items"])
    rid = batch["items"][1]["request_id"]
    selection = {"folder": "", "tags": ["手工核对"]}
    assert client.put(
        f"/api/v1/ai/analyses/{rid}/selection",
        json=dict(operation_id=uid(), library_epoch=client.epoch, expected_revision="0", selection=selection),
    ).is_success
    items = client.get("/api/v1/ai/organization/batches/" + result["id"]).json()["data"]["items"]
    assert items[0]["draft"] is None
    assert items[1]["draft"] == {"revision": "1", "selection": selection}


def test_undo_removes_only_untouched_empty_proposed_directories(client, db, monkeypatch):
    from app.modules.catalog.schema import folders

    enable(client)
    note = post(client, "/notes", title="资料", markdown="正文").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    root = next(r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"] if r["code"] == "work")
    proposal = {"parent_id": root, "segments": ["自动建议目录", "子目录"], "reason": "分类建议"}
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "总结",
            "keywords": [],
            "folder_candidates": [],
            "new_folder_proposals": [proposal],
            "tag_suggestions": [],
        },
    )
    rid = send(
        client, "/ai/analyses", note_id=note["id"], source_revision="1", provider_id=provider["id"]
    )["request_id"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + rid).json()["data"]
    payload = application(result)
    operation = post(
        client, f"/ai/analyses/{rid}/apply", new_folder_proposal=proposal, **payload
    ).json()["data"]["operation_id"]
    assert post(client, f"/ai/organization/operations/{operation}/undo").status_code == 200
    with db.engine.connect() as conn:
        assert not conn.scalar(select(folders.c.id).where(folders.c.name == "自动建议目录"))
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"] == "正文"


def test_group_keeps_valid_headers_if_one_reviewed_note_was_trashed(client, db, sql_calls):
    from sqlalchemy import delete
    from app.modules.ai.schema import analyses

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    ids = [
        post(client, "/notes", title=f"资料{i}", markdown="重要正文" * 2000).json()["data"]["id"]
        for i in range(6)
    ]
    batch = send(client, "/ai/organization/batches", provider_id=provider["id"], note_ids=ids)
    for _ in ids:
        assert run_once(db)
    path = "/api/v1/ai/organization/batches/" + batch["id"]
    items = client.get(path).json()["data"]["items"]
    op = uid()
    commands = {
        item["request_id"]: dict(**application(item["result"]), operation_id=op,
                                 library_epoch=client.epoch, tag_names=["整理"])
        for item in items
    }
    keys = list(commands)
    assert recycle(client, "note", ids[1], "1").is_success
    # Missing analysis rows must not mask an invalid grant.
    with db.engine.begin() as conn:
        conn.execute(delete(analyses).where(analyses.c.id.in_([keys[2], keys[5]])))
    commands[keys[2]]["edit_token"] = "过期"
    sql_calls.clear()
    response = post(client, "/ai/organization/apply", operation_id=op, items=commands)
    statements = [q for q in sql_calls if q.startswith("SELECT")]
    result = response.json()["data"]["items"]
    assert result[keys[1]] == {"error": "NOTE_DELETED"}
    assert result[keys[2]] == {"error": "EDIT_TOKEN_INVALID"}
    assert result[keys[5]] == {"error": "STALE_ANALYSIS"}
    assert post(client, "/ai/organization/apply", operation_id=op, items=commands).json()["data"]["items"] == result
    for i in (0, 3, 4):
        assert result[keys[i]]["applied"]
        note = client.get("/api/v1/notes/" + ids[i]).json()["data"]
        assert note["tags"] == ["整理"] and note["markdown"] == "重要正文" * 2000
    assert sum("ai_requests" in q or "ai_analyses" in q for q in statements) == 1
    assert not any("notes.markdown" in q for q in statements)


def test_group_reuses_committed_labels_only_and_keeps_raw_links_out_of_events(client, db, monkeypatch, sql_calls):
    from app.infrastructure.schema import events
    from app.modules.catalog.schema import note_tags

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=f"分组{i}").json()["data"] for i in range(5)]
    target = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]
                  if s["code"] == "work")
    nid, missing = notes[2]["id"], uid()
    with db.engine.begin() as conn:
        conn.execute(note_tags.insert().values(note_id=nid, tag_id=missing, library_id=notes[2]["library_id"]))
    monkeypatch.setattr(service, "invoke", lambda *args: {
        "summary": "总结", "keywords": [], "tag_suggestions": ["公用"],
        "folder_candidates": [{"folder_id": target, "reason": "主题匹配"}],
    })
    batch = send(client, "/ai/organization/batches", provider_id=provider["id"], note_ids=[n["id"] for n in notes])
    for _ in notes:
        assert run_once(db)
    items = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]["items"]
    op = uid()
    commands = {
        item["request_id"]: dict(**application(item["result"]), operation_id=op, library_epoch=client.epoch,
                                 folder_id=target, tag_names=["公用"])
        for item in items
    }
    keys = list(commands)
    # The first savepoint creates the new tag and then fails explicit tag validation.
    commands[keys[0]]["tag_ids"] = [uid()]
    commands[keys[-1]]["folder_id"] = "错误目录"
    sql_calls.clear()
    result = post(client, "/ai/organization/apply", operation_id=op, items=commands).json()["data"]["items"]
    statements = list(sql_calls)
    assert result[keys[0]] == {"error": "INVALID_INPUT"}
    assert result[keys[-1]] == {"error": "NOT_FOUND"}
    assert all(result[k]["applied"] for k in keys[1:-1])
    rows = [client.get("/api/v1/notes/" + n["id"]).json()["data"] for n in notes]
    for i in (0, -1):
        assert rows[i]["folder_id"] == notes[i]["folder_id"] and rows[i]["tags"] == []
    assert all(n["folder_id"] == target and n["tags"] == ["公用"] for n in rows[1:-1])
    with db.engine.connect() as conn:
        delta = conn.scalar(select(events.c.delta).where(events.c.entity_id == nid, events.c.operation_id == op))
        assert delta["tag_ids"] == [[], rows[2]["tag_ids"]]
        assert set(conn.scalars(select(note_tags.c.tag_id).where(note_tags.c.note_id == nid))) == {
            missing, *rows[2]["tag_ids"]
        }
    assert sum(q.startswith("SELECT") and "tags.name_key_hash =" in q for q in statements) == 2
    assert sum(q.startswith("SELECT") and "note_tags." in q for q in statements) == 2
    assert sum(q.startswith("SELECT folder_closure.descendant_id, folders.id") for q in statements) == 1
    assert sum(q.startswith("SELECT folders.id, folders.section_id, sections.code") for q in statements) == 1


def test_group_reads_distinct_tag_names_together_and_keeps_first_successful_spelling(
    client, db, monkeypatch, sql_calls,
):
    from app.modules.catalog.schema import tags

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    existing = post(client, "/tags", name="Base").json()["data"]["id"]
    names = [["É", "回滚"], [" e\u0301 ", "One", "base"], ["É", "Two"], ["不创建", " "],
             ["Three", "one", "三"], ["四", "四", "two"], ["五"]]
    notes = [post(client, "/notes", title=f"记录{i}").json()["data"] for i in range(len(names))]
    monkeypatch.setattr(service, "invoke", lambda *args: {
        "summary": "总结", "keywords": [], "tag_suggestions": ["One"], "folder_candidates": [],
    })
    batch = send(client, "/ai/organization/batches", provider_id=provider["id"], note_ids=[n["id"] for n in notes])
    for _ in notes:
        assert run_once(db)
    items = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]["items"]
    op = uid()
    commands = {
        item["request_id"]: dict(**application(item["result"]), operation_id=op, library_epoch=client.epoch,
                                 tag_names=labels)
        for item, labels in zip(items, names, strict=True)
    }
    keys = list(commands)
    commands[keys[0]]["tag_ids"] = [uid()]
    sql_calls.clear()
    response = post(client, "/ai/organization/apply", operation_id=op, items=commands).json()["data"]
    reads = [q for q in sql_calls if q.startswith("SELECT") and "tags.name_key_hash" in q]
    results = response["items"]
    assert all(results[keys[i]] == {"error": "INVALID_INPUT"} for i in (0, 3))
    assert all(results[keys[i]]["applied"] for i in (1, 2, 4, 5, 6))
    expected = [set(), {"é", "One", "Base"}, {"é", "Two"}, set(), {"Three", "One", "三"}, {"四", "Two"}, {"五"}]
    for note, labels in zip(notes, expected, strict=True):
        row = client.get("/api/v1/notes/" + note["id"]).json()["data"]
        assert set(row["tags"]) == labels
        assert (existing in row["tag_ids"]) == ("Base" in labels)
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(tags.c.name))) == set.union(*expected)
    assert post(client, "/ai/organization/apply", operation_id=op, items=commands).json()["data"] == response
    assert len(reads) == 2  # Initial group and the absent name first tried in a rolled-back savepoint.


def test_group_checks_original_tree_and_keeps_individual_undo(client, db, monkeypatch, sql_calls):
    from sqlalchemy import event
    from sqlalchemy.exc import SQLAlchemyError

    enable(client)
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    notes = [post(client, "/notes", title=f"整理{i}", markdown="正文").json()["data"] for i in range(5)]
    root = next(
        r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"]
        if r["code"] == "work"
    )
    proposal = {"parent_id": root, "segments": ["同一建议目录"], "reason": "主题相同"}
    monkeypatch.setattr(service, "invoke", lambda *args: {
        "summary": "总结", "keywords": [], "tag_suggestions": [],
        "folder_candidates": [], "new_folder_proposals": [proposal],
    })
    sql_calls.clear()
    batch = send(client, "/ai/organization/batches", provider_id=provider["id"],
                 note_ids=[n["id"] for n in notes])
    # One fresh directory index per preview and commit, regardless of batch size.
    assert sum(q.startswith("SELECT notes.folder_id, notes.title") for q in sql_calls) == 2
    assert sum(q.startswith("SELECT notes.id, notes.library_id") for q in sql_calls) == 2
    for _ in notes:
        assert run_once(db)
    sql_calls.clear()
    items = client.get("/api/v1/ai/organization/batches/" + batch["id"]).json()["data"]["items"]
    assert len(sql_calls) <= 8
    assert [item["note_id"] for item in items] == [n["id"] for n in notes]
    for item in items:
        request = client.get("/api/v1/ai/requests/" + item["request_id"]).json()["data"]
        assert request.pop("evidence")[0]["note_id"] == item["note_id"]
        assert item["result"] == request
    keys = [item["request_id"] for item in items]
    op = uid()
    payload = {
        item["request_id"]: dict(**application(item["result"]), library_epoch=client.epoch,
                                 operation_id=op, new_folder_proposal=proposal)
        for item in items
    }
    # 一篇有新版本，一篇缺少原始授权，一篇手动选择了未确认的建议。
    path = "/api/v1/notes/" + notes[1]["id"]
    current = client.get(path).json()["data"]
    assert client.patch(path + "/metadata", json=command(current, title="保留新标题")).is_success
    # A malformed target on an unauthorized item must never poison its siblings' directory lookup.
    payload[keys[2]].update(edit_token="", folder_id="错误目录")
    payload[keys[3]]["new_folder_proposal"] = {**proposal, "segments": ["未确认"]}
    payload[keys[3]]["tag_names"] = ["不应写入"]
    body = dict(operation_id=op, library_epoch=client.epoch, items=payload)
    writes = ("UPDATE ai_analyses ", "INSERT INTO ai_organization_operations ")
    before = snapshot(db)
    engine = client.app.state.db.engine

    def interrupt(conn, cursor, query, *args):
        if query.startswith(statement):
            raise SQLAlchemyError("interrupted application")

    for statement in writes:
        event.listen(engine, "after_cursor_execute", interrupt)
        try:
            failed = post(client, "/ai/organization/apply", **body)
            assert failed.status_code == 503 and failed.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        finally:
            event.remove(engine, "after_cursor_execute", interrupt)
        assert snapshot(db) == before

    sql_calls.clear()
    response = post(client, "/ai/organization/apply", **body)
    assert response.is_success
    notes_read = [q for q in sql_calls if q.startswith("SELECT notes.id")]
    assert len(notes_read) == 1 and "notes.markdown" not in notes_read[0]
    for statement in writes:
        assert sum(q.startswith(statement) for q in sql_calls) == 1
    assert sum(q.startswith("SELECT app_settings.") for q in sql_calls) == 1
    result = response.json()["data"]["items"]
    assert post(client, "/ai/organization/apply", **body).json()["data"]["items"] == result
    assert result[keys[1]]["error"] == "REVISION_CONFLICT"
    assert result[keys[2]]["error"] == "EDIT_TOKEN_INVALID"
    assert result[keys[3]]["error"] == "INVALID_INPUT"
    assert result[keys[0]]["applied"] and result[keys[4]]["applied"]
    assert result[keys[0]]["operation_id"] != result[keys[4]]["operation_id"]

    def read(i):
        return client.get("/api/v1/notes/" + notes[i]["id"]).json()["data"]

    target = read(0)["folder_id"]
    assert read(4)["folder_id"] == target != current["folder_id"]
    assert read(1)["title"] == "保留新标题"
    for i in [1, 2, 3]:
        assert read(i)["folder_id"] == current["folder_id"] and not read(i)["tags"]
    assert post(client, "/ai/organization/operations/" + result[keys[4]]["operation_id"] + "/undo").is_success
    assert read(4)["folder_id"] == current["folder_id"] and read(0)["folder_id"] == target
    # 上一组已改变目录，下一条命令必须重新分析。
    original = dict(**application(items[2]["result"]), library_epoch=client.epoch,
                    operation_id=uid(), new_folder_proposal=proposal)
    next_result = post(client, "/ai/organization/apply", items={keys[2]: original})
    assert next_result.json()["data"]["items"][keys[2]]["error"] == "PREVIEW_CHANGED"
