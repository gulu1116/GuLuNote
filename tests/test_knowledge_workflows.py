import json

import pytest
from app.core.types import uid
from app.modules.ai import service
from app.worker.main import run_once
from api_client import command, post
from trash_commands import recycle
from ai_commands import enable, send
from note_commands import edit, put


def setup(c):
    enable(c)
    n = post(c, "/notes", title="连接池", markdown="不能直接提高连接数。应先看日志。").json()[
        "data"
    ]
    p = post(c, "/providers", display_name="模拟知识工作流", kind="mock").json()["data"]
    return n, p


def ask(c, db, p, n, workflow, **fields):
    r = send(
        c,
        "/ai/questions",
        question="测试知识工作流",
        mode="basic",
        provider_id=p["id"],
        workflow=workflow,
        scope=fields.pop("scope", {"kind": "selected_notes", "note_ids": [n["id"]]}),
        **fields,
    )
    id = r["request_id"]
    assert run_once(db)
    return c.get("/api/v1/ai/requests/" + id).json()["data"]


@pytest.mark.parametrize("field", ["library_id", "library_epoch"])
def test_collection_preview_rejects_a_stale_library_before_matching_notes(client, field):
    post(client, "/notes", title="当前库私有笔记")
    response = post(client, "/ai/collections/preview", filters={}, **{field: uid()})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LIBRARY_EPOCH_CHANGED"
    assert "当前库私有笔记" not in response.text


def test_smart_collection_preview_is_whitelisted_and_never_moves_notes(client):
    roots = {
        r["code"]: r["root_folder_id"]
        for r in client.get("/api/v1/sections").json()["data"]["items"]
    }
    work = post(client, "/notes", title="工作资料", folder_id=roots["work"]).json()["data"]
    post(client, "/notes", title="生活资料", folder_id=roots["life"])
    post(client, "/tasks", title="继续处理", note_ids=[work["id"]])
    filters = {"section": "work", "days": 14, "pending_task": True}
    preview = post(client, "/ai/collections/preview", filters=filters).json()["data"]
    assert preview["note_ids"] == [work["id"]]
    collection = post(client, "/ai/collections", name="近期工作", filters=filters).json()["data"]
    assert (
        post(client, "/ai/collections/preview", filters={"sql": "DROP TABLE notes"}).status_code
        == 422
    )
    assert (
        post(
            client, "/ai/collections/" + collection["id"] + "/delete", expected_revision="1"
        ).status_code
        == 200
    )
    assert client.get("/api/v1/notes/" + work["id"]).json()["data"]["folder_id"] == roots["work"]
    assert len(client.get("/api/v1/notes").json()["data"]["items"]) == 2


def test_collection_filters_revision_and_validation_precedence(client):
    base = "/ai/collections"
    note = post(client, "/notes", title="读写", markdown="勿作为筛选结果返回").json()["data"]
    filters = {"folder_id": note["folder_id"], "pending_task": False, "tag": None}
    saved = post(client, base, name="  初版 ", filters=filters).json()["data"]
    update = {"id": saved["id"], "expected_revision": saved["revision"], "filters": filters}
    assert post(client, base, name="二版", **update).json()["data"]["revision"] == "2"
    assert post(client, base, name="旧版", **update).status_code == 409
    missing = {"folder_id": uid()}
    for path, args in ((base, {"id": uid(), "name": " "}), (base + "/preview", {})):
        assert post(client, path, filters=missing, **args).status_code == 404
        assert post(client, path, filters={"pending_task": 1}, **args).status_code == 422

    listing = client.get("/api/v1" + base).json()
    assert set(listing["meta"]) == {"request_id"}
    row, = listing["data"]["items"]
    assert row["name"] == "二版" and row["revision"] == "2" and row["updated_at"].endswith("Z")
    assert row["filters_json"] == {"folder_id": note["folder_id"], "pending_task": False}
    result = post(client, base + "/preview", filters=row["filters_json"]).json()["data"]
    assert result["note_ids"] == [note["id"]]
    assert result["items"] == [{k: note[k] for k in ("id", "folder_id", "title", "updated_at")}]
    path = base + "/" + saved["id"] + "/delete"
    assert post(client, path, expected_revision="1").status_code == 409
    assert post(client, path, expected_revision="2").is_success
    assert post(client, path, expected_revision="2").status_code == 404


def test_natural_filter_interpretation_does_not_send_note_bodies(client, db, monkeypatch):
    n, p = setup(client)
    seen = []

    def invoke(*args):
        seen.append(json.loads(args[2][-1]["content"]))
        return {
            "answer": "最近两周的工作资料",
            "citations": [],
            "filters": {"section": "work", "days": 14},
        }

    monkeypatch.setattr(service, "invoke", invoke)
    r = ask(client, db, p, n, "collection", scope={"kind": "all"})
    assert r["state"] == "completed" and r["result_json"]["filters"]["days"] == 14
    assert not seen[0]["evidence"]


def assert_no_separate_job_read(queries):
    assert not any("FROM jobs WHERE jobs.id =" in " ".join(sql.split()) for sql in queries)


def test_project_card_caches_real_sources_and_preserves_personal_notes(
    client, db, monkeypatch, sql_calls
):
    n, p = setup(client)
    calls = []
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: (
            calls.append(1) or {"answer": "## 上次结论\n先看日志 [E1]", "citations": ["E1"]}
        ),
    )
    task = post(client, "/tasks", title="实际待办", note_ids=[n["id"]]).json()["data"]
    r = ask(
        client,
        db,
        p,
        n,
        "project",
        scope={"kind": "selected_notes", "note_ids": [n["id"]], "include_tasks": True,
               "task_ids": [task["id"]]},
    )
    sql_calls.clear()
    card = post(client, "/ai/cards", request_id=r["id"], kind="project", title="项目接续").json()[
        "data"
    ]["ids"][0]
    assert_no_separate_job_read(sql_calls)
    assert client.get("/api/v1/ai/cards/" + card).json()["data"]["state"] == "current"
    assert client.get("/api/v1/ai/cards/" + card).json()["data"]["tasks"][0]["title"] == "实际待办"
    assert len(calls) == 1
    assert (
        put(
            client, "/ai/cards/" + card, expected_revision="1", user_notes="人工备注保留"
        ).status_code
        == 200
    )
    path = "/api/v1/notes/" + n["id"]
    original = client.get(path).json()["data"]
    assert client.patch(path + "/metadata", json=command(original, title="改名不改内容")).status_code == 200
    current = client.get("/api/v1/ai/cards/" + card).json()["data"]
    assert current["state"] == "current" and current["sources"][0]["metadata_changed"]
    edit(client, n, "新的结论：应先看完整日志。")
    assert client.get("/api/v1/ai/cards/" + card).json()["data"]["state"] == "changed"
    r = ask(client, db, p, n, "project")
    assert (
        post(
            client,
            "/ai/cards",
            request_id=r["id"],
            kind="project",
            title="项目接续",
            card_id=card,
            expected_revision="2",
        ).status_code
        == 200
    )
    assert (
        client.get("/api/v1/ai/cards/" + card).json()["data"]["payload"]["user_notes"]
        == "人工备注保留"
    )
    assert len(calls) == 2
    current = client.get("/api/v1/ai/cards/" + card).json()["data"]
    assert current["history"][0]["body"] == "## 上次结论\n先看日志 [E1]"
    assert current["history"][0]["sources"][0]["status"] == "changed"


def test_personal_card_edits_preserve_history_and_json_types(client, db, monkeypatch, sql_calls):
    from sqlalchemy import select, update
    from app.modules.ai.schema import knowledge_cards as cards

    note, provider = setup(client)
    monkeypatch.setattr(
        service, "invoke", lambda *a: {"answer": "项目答复 [E1]", "citations": ["E1"]}
    )
    request = ask(client, db, provider, note, "project")
    path = "/ai/cards"
    saved = post(client, path, request_id=request["id"], kind="project").json()["data"]
    card = saved["ids"][0]
    path += "/" + card

    def read():
        with db.engine.connect() as conn:
            return conn.execute(select(cards).where(cards.c.id == card)).mappings().one()

    original = read()
    payload = dict(original["payload_json"])
    payload.update(
        history=[{"sources": original["sources_json"], "body": "旧版本🙂" * 2000}],
        nested={"paused": False, "user_notes": None, "v": [1, True, None]},
    )
    with db.engine.begin() as conn:
        conn.execute(update(cards).where(cards.c.id == card).values(payload_json=payload))
    text = '𠀀\n"原文"\\\t👨‍👩‍👧‍👦'
    change = dict(expected_revision="1", operation_id=uid(), user_notes=text, paused=True)
    sql_calls.clear()
    response = put(client, path, **change)
    assert response.status_code == 200
    reads = [q for q in sql_calls if "FROM knowledge_cards" in q]
    assert len(reads) == 1
    assert all(f"knowledge_cards.{k}" not in reads[0] for k in ("sources_json", "body", "payload_json"))
    assert put(client, path, **change).json()["data"] == response.json()["data"]
    assert put(client, path, expected_revision="1", user_notes="过时").status_code == 409
    first = read()
    assert first["revision"] == 2 and first["payload_json"] == {**payload, "paused": True, "user_notes": text}
    assert first["payload_json"]["paused"] is True
    assert put(client, path, expected_revision="2", user_notes="", paused=False,
               question="附加问题", answer="更正答复").is_success
    assert put(client, path, expected_revision="3", user_notes=None).is_success
    last = read()
    assert last["revision"] == 4
    assert last["title"] == original["title"] and last["body"] == "更正答复"
    assert last["sources_json"] == original["sources_json"]
    assert last["payload_json"] == {
        **payload, "paused": False, "user_notes": "", "question": "附加问题", "answer": "更正答复",
        "manually_edited": True,
    }
    assert last["payload_json"]["paused"] is False


def test_project_context_checks_selected_and_saved_members_once_without_hiding_broken_folders(client, db):
    from sqlalchemy import event, update
    from app.core.types import digest, now
    from app.infrastructure.uow import ReadContext
    from app.modules.ai.knowledge_cards import project_context
    from app.modules.ai.schema import collections
    from app.modules.notes.schema import notes

    root = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]
                if s["code"] == "work")
    ids = [post(client, "/notes", title=name, folder_id=root).json()["data"]["id"] for name in "AB"]
    task = post(client, "/tasks", title="关联待办", note_ids=[ids[1]]).json()["data"]
    saved = post(client, "/ai/collections", name="近期", filters={
        "folder_id": root, "section": "work", "days": 1, "pending_task": True
    }).json()["data"]["id"]

    def project(selection, cid=None):
        ref = {"collection": cid} if cid else {}
        sql.clear()
        row = dict(scope_json=selection, payload_json={"scope_ref": ref})
        return project_context(tx, row, {})

    with db.engine.begin() as conn:
        tx = ReadContext(conn, db.identity(conn))
        conn.execute(update(notes).where(notes.c.id == ids[1]).values(archived_at=now()))
        sql = []
        event.listen(conn, "before_cursor_execute", lambda c, cur, q, *args: sql.append(q))
        selected = dict(kind="selected_notes", note_ids=[ids[1], ids[0], ids[1] + " ", ids[0]])
        all_items = project(selected)
        assert len(sql) == 2
        assert all_items[:2] == (2, digest(sorted(ids)))
        assert [t["id"] for t in all_items[2]] == [task["id"]]
        assert project(dict(selected, include_archived=False)) == (1, digest(ids[:1]), [])
        assert len(sql) == 2
        assert project({}, saved) == (1, digest(ids[1:]), all_items[2])
        assert len(sql) == 4  # Filters, explicit folder, checked members, tasks.
        assert project(dict(selected, note_ids=[])) is None
        assert project(dict(selected, note_ids=[uid()])) is None
        assert project(dict(selected, include_archived=1)) is None
        conn.execute(update(collections).where(collections.c.id == saved).values(filters_json={"tag": "无命中"}))
        assert project({}, saved) is None
        conn.execute(update(collections).where(collections.c.id == saved).values(filters_json={}))
        assert project({}, saved) == all_items
        assert len(sql) == 3
        # A dangling folder must invalidate the scope, even for an archived member filtered from output.
        conn.execute(update(notes).where(notes.c.id == ids[1]).values(folder_id=uid()))
        assert project(dict(selected, include_archived=False)) is None
        assert project({}, saved) is None


def test_project_card_tracks_current_collection_membership(client, db, monkeypatch):
    n, p = setup(client)
    collection = post(client, "/ai/collections", name="全部资料", filters={}).json()["data"]
    monkeypatch.setattr(
        service, "invoke", lambda *a: {"answer": "先看日志 [E1]", "citations": ["E1"]}
    )
    r = ask(client, db, p, n, "project")
    card = post(
        client,
        "/ai/cards",
        request_id=r["id"],
        kind="project",
        scope_ref={"collection": collection["id"]},
    ).json()["data"]["ids"][0]
    assert client.get("/api/v1/ai/cards/" + card).json()["data"]["state"] == "current"
    post(client, "/notes", title="新加入的资料")
    current = client.get("/api/v1/ai/cards/" + card).json()["data"]
    assert current["state"] == "changed" and current["scope_count"] == 2
    post(client, "/ai/collections/" + collection["id"] + "/delete", expected_revision="1")
    current = client.get("/api/v1/ai/cards/" + card).json()["data"]
    assert current["scope_warning"] and current["state"] == "changed"


def test_project_list_keeps_each_signature_and_refreshes_shared_scopes(client, db, monkeypatch, sql_calls):
    from sqlalchemy import select
    from app.modules.ai.schema import knowledge_cards as cards

    note, provider = setup(client)
    monkeypatch.setattr(service, "invoke", lambda *a: {"answer": "日志 [E1]", "citations": ["E1"]})
    request = ask(client, db, provider, note, "project")
    id = post(client, "/ai/cards", request_id=request["id"], kind="project").json()["data"]["ids"][0]
    collection = post(client, "/ai/collections", name="全部资料", filters={}).json()["data"]["id"]
    with db.engine.begin() as conn:
        first = conn.execute(select(cards).where(cards.c.id == id)).mappings().one()
        rows = []
        for i in range(9):
            payload = dict(first["payload_json"])
            if i < 6:
                payload["scope_ref"] = dict(collection=collection)
            if i % 2:
                payload["scope_signature"] = "obsolete"
            rows.append(dict(first, id=uid(), slot=str(i + 1), payload_json=payload))
        conn.execute(cards.insert(), rows)

    def listing():
        page = client.get("/api/v1/ai/cards?kind=project").json()["data"]
        return {row["id"]: row for row in page["items"]}

    sql_calls.clear()
    before = listing()
    assert len(sql_calls) <= 12  # Two scopes, including one saved collection, across ten cards.
    assert len(before) == 10 and before[id]["state"] == "current"
    for i, row in enumerate(rows):
        assert before[row["id"]]["scope_changed"] == bool(i % 2)
    second = post(client, "/notes", title="后来加入").json()["data"]
    post(client, "/tasks", title="新增任务", note_ids=[second["id"]])
    after = listing()
    assert after[id]["tasks"] == [] and after[id]["scope_count"] == 1
    for row in rows[:6]:
        card = after[row["id"]]
        assert card["scope_count"] == 2 and card["scope_changed"]
        assert [task["title"] for task in card["tasks"]] == ["新增任务"]
    assert post(client, f"/ai/collections/{collection}/delete", expected_revision="1").is_success
    last = listing()
    for row in rows[:6]:
        assert last[row["id"]]["scope_warning"]
    assert last[id] == after[id]


def test_confirmed_knowledge_survives_real_backup_and_restore(client, db, monkeypatch, tmp_path, trial_restore):
    from app.supervisor import backup
    from app.modules.ai.schema import knowledge_cards, collections
    from sqlalchemy import select

    n, p = setup(client)
    collection = post(client, "/ai/collections", name="保留合集", filters={"days": 14}).json()[
        "data"
    ]
    monkeypatch.setattr(
        service, "invoke", lambda *a: {"answer": "先看日志 [E1]", "citations": ["E1"]}
    )
    r = ask(client, db, p, n, "project")
    id = post(client, "/ai/cards", request_id=r["id"], kind="project").json()["data"]["ids"][0]
    assert (
        put(
            client, "/ai/cards/" + id, expected_revision="1", user_notes="备份后保留的备注"
        ).status_code
        == 200
    )
    target = tmp_path / "knowledge.zip"
    backup.backup(db, target)
    assert post(client, "/ai/cards/" + id + "/delete", expected_revision="2").status_code == 200
    with trial_restore(target) as restored:
        with restored.engine.connect() as conn:
            row = (
                conn.execute(select(knowledge_cards).where(knowledge_cards.c.id == id))
                .mappings()
                .one()
            )
            assert (
                row["body"] == "先看日志 [E1]"
                and row["payload_json"]["user_notes"] == "备份后保留的备注"
            )
            assert row["sources_json"][0]["note_id"] == n["id"]
            assert (
                conn.scalar(select(collections.c.name).where(collections.c.id == collection["id"]))
                == "保留合集"
            )
            assert restored.identity(conn)["epoch"] != client.epoch


def test_study_cards_require_real_quotes_deduplicate_and_block_changed_sources(
    client, db, monkeypatch
):
    n, p = setup(client)

    def output(quote):
        return {
            "answer": "自测建议",
            "citations": ["E1"],
            "cards": [
                {
                    "question": "排查前应做什么？",
                    "answer": quote,
                    "quote": quote,
                    "evidence_id": "E1",
                }
            ],
        }

    monkeypatch.setattr(service, "invoke", lambda *args: output("编造的原文"))
    failed = ask(client, db, p, n, "study")
    assert failed["state"] in {"failed", "needs_confirmation"}
    assert failed["result_json"] is None and failed["error"] == "PROVIDER_FORMAT"
    monkeypatch.setattr(service, "invoke", lambda *args: output("应先看日志。"))
    r = ask(client, db, p, n, "study")
    assert r["state"] == "completed"
    first = post(client, "/ai/cards", request_id=r["id"], kind="study").json()["data"]["ids"]
    assert (
        post(client, "/ai/cards", request_id=r["id"], kind="study").json()["data"]["ids"] == first
    )
    id = first[0]
    assert (
        put(client, "/ai/cards/" + id, expected_revision="1", review="remembered").status_code
        == 200
    )
    assert put(client, "/ai/cards/" + id, expected_revision="2", paused=True).status_code == 200
    assert put(client, "/ai/cards/" + id, expected_revision="3", review="again").status_code == 409
    edit(client, n, "原结论已修改。")
    assert client.get("/api/v1/ai/cards/" + id).json()["data"]["state"] == "changed"
    current = client.get("/api/v1/notes/" + n["id"]).json()["data"]
    assert recycle(client, "note", n["id"], current["revision"]).status_code == 200
    preview = post(client, "/trash/previews", target_type="note", target_id=n["id"]).json()["data"]
    post(client, "/deletions", preview_token=preview["preview_token"])
    assert run_once(db)
    data = client.get("/api/v1/ai/cards/" + id)
    assert data.json()["data"]["state"] == "missing" and "应先看日志" not in data.text


def test_study_confirmation_only_recreates_removed_slots_in_request_order(
    client, db, monkeypatch, sql_calls
):
    from datetime import datetime, timedelta
    from itertools import count
    from app.modules.ai import knowledge_cards

    note, provider = setup(client)
    quote = "应先看日志。"
    cards = [dict(question=f"题目 {i}", answer=quote, quote=quote, evidence_id="E1") for i in range(5)]
    monkeypatch.setattr(service, "invoke", lambda *a: dict(answer="自测", citations=["E1"], cards=cards))
    request = ask(client, db, provider, note, "study")

    def confirm():
        return post(client, "/ai/cards", request_id=request["id"], kind="study").json()["data"]["ids"]

    def card(id):
        return client.get("/api/v1/ai/cards/" + id).json()["data"]

    ticks = count()
    midnight = datetime(2026, 12, 29, 15, 59, 59, 999997)
    monkeypatch.setattr(knowledge_cards, "now", lambda: midnight + timedelta(microseconds=next(ticks)))
    sql_calls.clear()
    first = confirm()
    assert sum("INSERT INTO knowledge_cards" in call for call in sql_calls) == 1
    assert sum("FROM knowledge_cards" in call for call in sql_calls) == 1
    assert len(first) == len(set(first)) == 5
    assert [card(id)["payload"]["due_date"] for id in first] == ["2026-12-29"] + ["2026-12-30"] * 4
    assert put(client, "/ai/cards/" + first[2], expected_revision="1", user_notes="保留").is_success
    for id in first[1::2]:
        assert post(client, f"/ai/cards/{id}/delete", expected_revision="1").is_success
    again = confirm()
    assert again[::2] == first[::2] and not set(again[1::2]).intersection(first)
    assert len(set(again)) == 5 and confirm() == again
    assert [card(id)["title"] for id in again] == [q["question"] for q in cards]
    assert card(again[2])["payload"]["user_notes"] == "保留"


def test_study_pagination_checks_only_visible_content_and_keeps_user_notes(
    client, db, monkeypatch, sql_calls
):
    note, provider = setup(client)
    quote = "应先看日志。"
    cards = [
        dict(question=f"排查步骤 {i}", answer=quote, quote=quote, evidence_id="E1")
        for i in range(5)
    ]
    result = dict(answer="自测", citations=["E1"], cards=cards)
    monkeypatch.setattr(service, "invoke", lambda *args: result)
    request = ask(client, db, provider, note, "study")
    ids = post(client, "/ai/cards", request_id=request["id"], kind="study").json()["data"]["ids"]

    def page(**params):
        result = client.get("/api/v1/ai/cards", params={"kind": "study", **params})
        assert result.status_code == 200
        return result.json()["data"]

    sql_calls.clear()
    all_cards = page()["items"]
    assert len(sql_calls) <= 5  # identity, page, note bodies and paths, independent of card count
    assert len(ids) == 5 and {c["id"] for c in all_cards} == set(ids)
    assert page(limit=2) == {"items": all_cards[:2], "next_offset": 2}
    assert page(limit=3, offset=2, q=" 日志 ") == {"items": all_cards[2:], "next_offset": None}
    assert page(offset=5) == {"items": [], "next_offset": None}
    assert put(client, "/ai/cards/" + ids[1], expected_revision="1", user_notes="仅个人笔记").is_success
    assert recycle(client, "note", note["id"], note["revision"]).is_success
    for query in ("日志", "排查步骤"):
        assert page(q=query) == {"items": [], "next_offset": None}
    hidden = page(q="来源不可用", limit=2, offset=2)
    assert hidden["next_offset"] == 4 and len(hidden["items"]) == 2
    for card in hidden["items"]:
        assert card["body"] == "" and card["sources"][0]["status"] == "missing"
    personal, = page(q="个人笔记")["items"]
    assert personal["id"] == ids[1] and personal["payload"]["user_notes"] == "仅个人笔记"


def test_card_search_only_reads_bodies_for_visible_hits_on_a_deep_page(client, db, monkeypatch):
    from sqlalchemy import select
    from app.modules.ai import knowledge_sources
    from app.modules.ai.schema import knowledge_cards as cards

    note, provider = setup(client)
    text = "应先看日志。"
    question = dict(question="排查", answer=text, quote=text, evidence_id="E1")
    monkeypatch.setattr(service, "invoke", lambda *a: dict(answer="自测", citations=["E1"], cards=[question]))
    request = ask(client, db, provider, note, "study")
    initial, = post(client, "/ai/cards", request_id=request["id"], kind="study").json()["data"]["ids"]
    notes = [post(client, "/notes", title=f"记录{i}", markdown=f"现在的正文{i}").json()["data"]
             for i in range(8)]
    with db.engine.begin() as conn:
        template = conn.execute(select(cards).where(cards.c.id == initial)).mappings().one()
        ref = template["sources_json"][0]
        rows = []
        for i, item in enumerate(notes):
            current = dict(ref, id=item["id"], note_id=item["id"])
            refs = [current, dict(ref, id=uid())] if i in (2, 6) else [current, current]
            rows.append(dict(template, id=uid(), slot=f"n{i}", title="检索", sources_json=refs))
        conn.execute(cards.insert(), rows)

    def page(**params):
        return client.get("/api/v1/ai/cards", params=params).json()["data"]

    full = page()["items"]
    visible = [r for r in full if r["title"] == "检索"]
    hidden = [r for r in full if r["state"] == "missing"]
    assert len(visible) == 6 and len(hidden) == 2
    loaded = []
    original = knowledge_sources.visible_bodies

    def read(tx, ids):
        for row in original(tx, ids):
            loaded.append(row[0])
            yield row

    monkeypatch.setattr(knowledge_sources, "visible_bodies", read)
    result = page(q="检索", offset=3, limit=2)
    assert result == {"items": visible[3:5], "next_offset": 5}
    assert sorted(loaded) == sorted(row["sources"][0]["id"] for row in visible[3:5])
    loaded.clear()
    assert page(q="来源不可用", limit=1) == {"items": hidden[:1], "next_offset": 1}
    assert loaded == [hidden[0]["sources"][0]["id"]]
    loaded.clear()
    assert page(q="检索", offset=6, limit=2) == {"items": [], "next_offset": None}
    assert not loaded

    # The first query is the authorization boundary for IDs used by the rest of this page.
    from sqlalchemy import event, update

    moved = False

    def move_after_filter(conn, cursor, statement, *args):
        nonlocal moved
        if not moved and statement.startswith("SELECT") and "knowledge_cards" in statement:
            moved = True
            with db.engine.begin() as other:
                other.execute(update(cards).where(cards.c.slot.like("n%")).values(epoch=uid()))

    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", move_after_filter)
    try:
        assert page(q="检索", offset=3, limit=2) == result
    finally:
        event.remove(engine, "after_cursor_execute", move_after_filter)
    assert moved and page(q="检索") == {"items": [], "next_offset": None}


def test_card_search_matches_displayed_fields_across_tied_and_hidden_rows(client, db, monkeypatch, sql_calls):
    from sqlalchemy import select
    from app.modules.ai.schema import knowledge_cards as cards

    note, provider = setup(client)
    text = "应先看日志。"
    question = dict(question="排查", answer=text, quote=text, evidence_id="E1")
    monkeypatch.setattr(service, "invoke", lambda *a: dict(answer="自测", citations=["E1"], cards=[question]))
    request = ask(client, db, provider, note, "study")
    initial = post(client, "/ai/cards", request_id=request["id"], kind="study").json()["data"]["ids"][0]
    with db.engine.begin() as conn:
        template = conn.execute(select(cards).where(cards.c.id == initial)).mappings().one()
        entries = []
        for i in range(141):
            source = dict(template["sources_json"][0])
            if i % 11 == 0:
                source["id"] = uid()
            payload = dict(template["payload_json"], source_deleted=i % 13 == 0)
            if i % 5 == 0:
                payload["user_notes"] = "Straße" if i % 2 else "null"
            entries.append(dict(template, id=uid(), slot=f"x{i}", sources_json=[source],
                                title=f"第{i}题", body="Straße 原文", payload_json=payload))
        conn.execute(cards.insert(), entries)

    def page(q="", offset=0, limit=100):
        params = dict(kind="study", q=q, offset=offset, limit=limit)
        return client.get("/api/v1/ai/cards", params=params).json()["data"]

    sql_calls.clear()
    assert page("无匹配内容") == {"items": [], "next_offset": None}
    assert len(sql_calls) <= 2  # Identity and searchable fields only, regardless of history length.
    assert not any("sources_json" in statement for statement in sql_calls)
    rendered = page()["items"] + page(offset=100)["items"]
    assert len(rendered) == 142
    assert [item["id"] for item in rendered] == sorted([initial, *(row["id"] for row in entries)])
    assert page(offset=139, limit=2) == {"items": rendered[139:141], "next_offset": 141}
    assert page(offset=141, limit=1) == {"items": rendered[141:], "next_offset": None}
    assert page(offset=142) == {"items": [], "next_offset": None}
    for term, offset in (("strasse", 100), ("来源不可用", 4), ("NULL", 9), ("原文", 117)):
        matches = [
            row for row in rendered
            if any(term.casefold() in field.casefold() for field in (
                row["title"], row["body"], row["payload"].get("user_notes", "")
            ))
        ]
        assert page(term, offset, 7) == {
            "items": matches[offset:offset + 7],
            "next_offset": offset + 7 if len(matches) > offset + 7 else None,
        }


def selection_apply(result):
    origin = result["apply_origin"]
    return dict(request_id=result["id"], expected_revision=origin["revision"], action="replace",
                library_id=origin["library_id"], edit_token=origin["edit_token"],
                authorization_version=origin["authorization_version"], operation_id=uid())


def test_selection_edit_reads_only_selection_and_preserves_rest_with_undo(
    client, db, monkeypatch, sql_calls
):
    n, p = setup(client)
    text = "未选择的 PRIVATE_UNSELECTED\n选段😀不能提高20个连接。\n未选择的末尾"
    edit(client, n, text)
    quote = "选段😀不能提高20个连接。"
    start = text.index(quote)
    seen = []

    def invoke(*args):
        seen.append(json.loads(args[2][-1]["content"]))
        return {"answer": "整理选段", "citations": ["E1"], "replacement": "不能提高20个连接😀。"}

    monkeypatch.setattr(service, "invoke", invoke)
    r = ask(
        client,
        db,
        p,
        n,
        "rewrite",
        selection={
            "start": start,
            "end": start + len(quote),
            "quote": quote,
            "source_revision": "2",
        },
    )
    assert r["state"] == "completed" and seen[0]["evidence"][0]["excerpt"] == quote
    assert "PRIVATE_UNSELECTED" not in json.dumps(seen, ensure_ascii=False)
    proof = selection_apply(r)
    assert proof["expected_revision"] == "2"
    sql_calls.clear()
    applied = post(client, "/ai/selection/apply", **proof).json()["data"]
    assert_no_separate_job_read(sql_calls)
    actual = client.get("/api/v1/notes/" + n["id"]).json()["data"]
    assert actual["markdown"] == text.replace(quote, "不能提高20个连接😀。")
    replay = post(client, "/ai/selection/apply", **proof)
    assert replay.headers["x-operation-replayed"] == "true" and replay.json()["data"] == applied
    # A fresh operation cannot reapply the old selection after the revision changed.
    duplicate = post(client, "/ai/selection/apply", **dict(proof, operation_id=uid()))
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "REVISION_CONFLICT"
    assert client.get("/api/v1/notes/" + n["id"]).json()["data"] == actual
    assert post(client, "/ai/selection/" + applied["id"] + "/undo").status_code == 200
    assert client.get("/api/v1/notes/" + n["id"]).json()["data"]["markdown"] == text
    assert len(client.get("/api/v1/notes/" + n["id"] + "/versions").json()["data"]["items"]) >= 2


def test_selection_conflict_never_overwrites_later_edits(client, db, monkeypatch):
    n, p = setup(client)
    quote = "不能直接提高连接数。"
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "answer": "说明",
            "citations": ["E1"],
            "replacement": "不能直接提高连接数，应先看日志。",
        },
    )
    r = ask(
        client,
        db,
        p,
        n,
        "rewrite",
        selection={"start": 0, "end": len(quote), "quote": quote, "source_revision": "1"},
    )
    proof = selection_apply(r)
    assert proof["expected_revision"] == "1"
    edit(client, n, "用户后来写下的新内容。")
    conflict = post(client, "/ai/selection/apply", **proof)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "REVISION_CONFLICT"
    assert (
        client.get("/api/v1/notes/" + n["id"]).json()["data"]["markdown"]
        == "用户后来写下的新内容。"
    )


def test_deleted_selection_is_not_exposed_by_request_recovery(client, db, monkeypatch):
    from sqlalchemy import select, update
    from app.infrastructure.schema import jobs

    n, p = setup(client)
    quote = "不能直接提高连接数。"
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *a: {"answer": "整理选段", "citations": ["E1"], "replacement": quote},
    )
    r = ask(
        client,
        db,
        p,
        n,
        "rewrite",
        selection={"start": 0, "end": len(quote), "quote": quote, "source_revision": "1"},
    )
    assert r["selection"]["quote"] == quote
    other = post(client, "/notes", title="unrelated", markdown=quote).json()["data"]
    control = ask(client, db, p, other, "rewrite",
                  selection={"start": 0, "end": len(quote), "quote": quote, "source_revision": "1"})

    def payload(conn, job_id):
        return conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == job_id))

    with db.engine.begin() as conn:
        untouched = payload(conn, control["job_id"])
        original = payload(conn, r["job_id"])
        original.update(nested={"selection": "keep", "frozen": [1, True, None]}, context_summary={"count": 3})
        conn.execute(update(jobs).where(jobs.c.id == r["job_id"]).values(payload_json=original))
    assert recycle(client, "note", n["id"], "1").status_code == 200
    preview = post(client, "/trash/previews", target_type="note", target_id=n["id"]).json()["data"]
    post(client, "/deletions", preview_token=preview["preview_token"])
    assert run_once(db)
    current = client.get("/api/v1/ai/requests/" + r["id"])
    assert current.json()["data"]["state"] == "sources_deleted" and quote not in current.text
    with db.engine.connect() as conn:
        cleaned = payload(conn, r["job_id"])
        assert "selection" not in cleaned
        assert cleaned == {k: v for k, v in original.items()
                           if k not in {"selection", "apply_origin", "context_summary", "frozen"}}
        assert payload(conn, control["job_id"]) == untouched


def test_saved_answer_keeps_source_watch_and_requires_confirmation_to_refresh(
    client, db, monkeypatch, sql_calls
):
    n, p = setup(client)
    monkeypatch.setattr(
        service, "invoke", lambda *args: {"answer": "需要先看日志。[E1]", "citations": ["E1"]}
    )
    r = ask(client, db, p, n, "general")
    saved = post(
        client, "/ai/requests/" + r["id"] + "/actions", kind="note", title="资料总结"
    ).json()["data"]
    watch = client.get("/api/v1/ai/cards?kind=summary&note_id=" + saved["id"]).json()["data"][
        "items"
    ][0]
    edit(client, n, "更新后的资料说明。")
    assert client.get("/api/v1/ai/cards/" + watch["id"]).json()["data"]["state"] == "changed"
    old = client.get("/api/v1/notes/" + saved["id"]).json()["data"]
    r = ask(
        client, db, p, n, "project", target_note_id=saved["id"], target_revision=old["revision"]
    )
    sql_calls.clear()
    assert (
        post(
            client,
            "/ai/cards/" + watch["id"] + "/refresh-summary",
            request_id=r["id"],
            expected_revision=old["revision"],
        ).status_code
        == 200
    )
    assert_no_separate_job_read(sql_calls)
    assert client.get("/api/v1/ai/cards/" + watch["id"]).json()["data"]["state"] == "current"


def test_card_read_keeps_source_title_and_folder_in_one_snapshot(client, db, monkeypatch):
    from sqlalchemy import event, update
    from app.core.types import content_hash, name_parts
    from app.modules.catalog.schema import folders
    from app.modules.notes.schema import notes

    _, provider = setup(client)
    sections = client.get("/api/v1/bootstrap").json()["data"]["sections"]
    root = next(s["root_folder_id"] for s in sections if s["code"] == "work")
    folder = post(client, "/folders", parent_id=root, name="原目录").json()["data"]["id"]
    note = post(client, "/notes", folder_id=folder, title="原标题", markdown="测试知识工作流").json()["data"]
    monkeypatch.setattr(service, "invoke", lambda *args: {"answer": "核对[E1]", "citations": ["E1"]})
    result = ask(client, db, provider, note, "general")
    saved = post(client, "/ai/requests/" + result["id"] + "/actions", kind="note").json()["data"]
    card, = client.get("/api/v1/ai/cards?kind=summary&note_id=" + saved["id"]).json()["data"]["items"]
    path = "/api/v1/ai/cards/" + card["id"]
    renamed = False

    def rename_after_read(conn, cursor, statement, *args):
        nonlocal renamed
        if not renamed and statement.startswith("SELECT") and "notes.markdown" in statement:
            renamed = True
            name, key, hashed = name_parts("新目录")
            with db.engine.begin() as other:
                other.execute(update(folders).where(folders.c.id == folder).values(
                    name=name, name_key=key, name_key_hash=hashed, revision=2))
                other.execute(update(notes).where(notes.c.id == note["id"]).values(
                    title="新标题", content_hash=content_hash("新标题", note["markdown"]), revision=2))

    def read():
        source, = client.get(path).json()["data"]["sources"]
        return source["current_title"], source["current_path"][-1], source["metadata_changed"]

    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", rename_after_read)
    try:
        assert read() == ("原标题", "原目录", False)
    finally:
        event.remove(engine, "after_cursor_execute", rename_after_read)
    assert renamed
    assert read() == ("新标题", "新目录", True)


def test_changed_card_sources_share_excerpts_only_within_one_note_and_snapshot(client, db, monkeypatch):
    from app.core.types import digest
    from app.infrastructure.uow import locked_tx
    from app.modules.ai import knowledge_sources, retrieval
    from app.modules.notes.schema import notes

    ids = [post(client, "/notes", title=title).json()["data"]["id"] for title in ("甲", "乙")]
    bodies = ["甲" * 9000 + " needle ", "乙" * 10000 + " needle "]
    prefix = "needle".ljust(300)
    original = retrieval.excerpt
    seen = []

    def read(body, words):
        seen.append((body, words))
        return original(body, words)

    monkeypatch.setattr(retrieval, "excerpt", read)
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        for nid, body in zip(ids, bodies, strict=True):
            conn.execute(notes.update().where(notes.c.id == nid).values(markdown=body))

        def source(nid, text):
            return dict(kind="note", id=nid, body_hash="old", title="甲", excerpt=text, path=[])

        refs = [source(ids[0], prefix + "1"), source(ids[0], prefix + "2"),
                source(ids[0], "甲"), source(ids[1], prefix), source(uid(), prefix)]
        first, again, other, second, missing = knowledge_sources.inspect(tx, refs)
        assert first["current_excerpt"] == again["current_excerpt"] == original(bodies[0], retrieval.terms(prefix))
        assert other["current_excerpt"] == original(bodies[0], retrieval.terms("甲"))
        assert second["current_excerpt"] == original(bodies[1], retrieval.terms(prefix))
        assert missing["status"] == "missing" and missing["current_excerpt"] == ""
        assert first["current_path"] == again["current_path"] and first["current_path"] is not again["current_path"]
        assert len(seen) == 3
        conn.execute(notes.update().where(notes.c.id == ids[0]).values(markdown="更新后"))
        fresh, current = knowledge_sources.inspect(tx, [refs[0], dict(refs[0], body_hash=digest("更新后"))])
        assert fresh["current_excerpt"] == "更新后"
        assert current["current_excerpt"] == prefix + "1" and current["status"] == "current"
        assert all("status" not in item for item in refs)


def test_card_source_body_bytes_and_unavailable_ancestors(client, db):
    from sqlalchemy import select, update
    from app.core.errors import Problem
    from app.core.types import content_hash, digest
    from app.infrastructure.uow import locked_tx
    from app.modules.ai import knowledge_sources
    from app.modules.catalog.schema import folders
    from app.modules.notes.schema import notes

    sections = client.get("/api/v1/bootstrap").json()["data"]["sections"]
    root = next(s["root_folder_id"] for s in sections if s["code"] == "work")
    parent = post(client, "/folders", parent_id=root, name="父目录").json()["data"]["id"]
    folder = post(client, "/folders", parent_id=parent, name="笔记").json()["data"]["id"]
    bodies = ["", "trailing blanks   ", "组合 e\u0301 / é\r\n🐾💡　", "行尾\n引号\"\\\0\t\n"]
    rows = [post(client, "/notes", folder_id=folder if i else root, title=str(i)).json()["data"]
            for i in range(len(bodies))]
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        evidence = []
        for n, body in zip(rows, bodies, strict=True):
            value = content_hash(n["title"], body)
            conn.execute(update(notes).where(notes.c.id == n["id"]).values(markdown=body, content_hash=value))
            evidence.append(dict(note_id=n["id"], source_revision=1, content_hash=value,
                                 title=n["title"], path_json=[], excerpt="摘录"))
        snapshots = knowledge_sources.snapshot(tx, evidence)
        assert [s["body_hash"] for s in snapshots] == [digest(body) for body in bodies]
        before = knowledge_sources.inspect(tx, snapshots + snapshots[-1:])
        assert [s["status"] for s in before] == ["current"] * (len(rows) + 1)
        assert before[-1] == before[-2] and before[-1]["current_path"][-2:] == ["父目录", "笔记"]
        conn.execute(update(folders).where(folders.c.id == parent).values(state="deleting"))
        after = knowledge_sources.inspect(tx, snapshots)
        assert after[0] == before[0]
        for source in after[1:]:
            assert source["status"] == "missing" and source["path"] == []
            assert source["current_excerpt"] == source["excerpt"] == ""
        with pytest.raises(Problem) as error:
            knowledge_sources.snapshot(tx, evidence)
        assert error.value.code == "NOTE_DELETED" and error.value.status == 410
        stored = dict(conn.execute(select(notes.c.id, notes.c.markdown)).all())
        assert [stored[n["id"]] for n in rows] == bodies
