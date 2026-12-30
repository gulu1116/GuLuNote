"""P01 task writes on an isolated, initialized test library."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.types import uid
from app.infrastructure.schema import metadata, events
from app.main import create_app
from api_client import origin, post
from trash_commands import recycle


def snapshot(db):
    with db.engine.connect() as c:
        return {
            name: sorted(map(repr, c.execute(select(table))))
            for name, table in metadata.tables.items()
        }


def test_task_edit_keeps_unavailable_links_until_explicit_removal(client, sql_calls):
    a, b = [post(client, "/notes", title=k).json()["data"]["id"] for k in ("可用", "删除")]
    task = post(client, "/tasks", title="联动", note_ids=[a, b]).json()["data"]
    path = "/api/v1/tasks/" + task["id"]
    assert recycle(client, "note", b, "1").status_code == 200
    current = client.get(path).json()["data"]
    only = {"note_ids": [a], "title": "不可丢失隐藏的关联"}
    stale = client.put(path, json={**origin(task), "operation_id": uid(), **only})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    dropped = client.put(path, json={**origin(current), "operation_id": uid(), **only})
    assert dropped.status_code == 409 and dropped.json()["error"]["message"] == "Keep all links and refresh"
    sql_calls.clear()
    changed = client.put(path, json={**origin(current), "operation_id": uid(), "title": "更名"}).json()["data"]
    assert changed["note_ids"] == sorted([a, b])
    assert [r["note_id"] for r in changed["note_links"] if r["is_broken"]] == [b]
    keep = dict(fields=dict(description="保留其他关联"), remove_note_ids=[b])
    removed = client.patch(path, json={**origin(changed), "operation_id": uid(), **keep}).json()["data"]
    assert removed["note_ids"] == [a] and removed["note_task_counts"] == {a: 1, b: 0}
    assert int(removed["revision"]) == int(changed["revision"]) + 1
    heads_read = [q for q in sql_calls if "FROM library_heads" in q]
    assert len(heads_read) == 2 and all("FOR UPDATE" in q for q in heads_read)
    assert not any("SELECT task_note_links.note_id FROM task_note_links" in " ".join(q.split())
                   for q in sql_calls)


def test_task_edit_can_repair_an_invalid_link_without_trusting_it(client, db):
    from api_client import command, data
    from app.modules.notes.schema import notes

    bad, keep = [data(post(client, "/notes", title=x))["id"] for x in ("异常", "保留")]
    first = data(post(client, "/tasks", title="关联", note_ids=[bad, keep]))
    path = "/api/v1/tasks/" + first["id"]
    assert recycle(client, "note", bad, "1").is_success
    old = data(client.get(path))
    with db.engine.begin() as conn:
        conn.execute(notes.update().where(notes.c.id == bad).values(library_id=uid()))

    before = snapshot(db)
    for fields, code in (
        (dict(expected_revision="999"), "REVISION_CONFLICT"),
        (dict(edit_token=first["edit_token"]), "EDIT_TOKEN_INVALID"),
        (dict(note_ids=[keep]), "REVISION_CONFLICT"),
        ({}, "INVALID_LINK"),
    ):
        request = {**command(old, title="不能写入"), **fields}
        response = client.put(path, json=request)
        assert response.status_code == 409 and response.json()["error"]["code"] == code
        assert snapshot(db) == before
    fixed = data(client.patch(path, json=command(old, fields={}, remove_note_ids=[bad])))
    assert fixed["note_ids"] == [keep] and fixed["note_task_counts"] == {keep: 1, bad: 0}
    assert data(client.get(path))["edit_token"] == fixed["edit_token"]


def test_task_receipts_equal_signed_readback_and_keep_event_identity(client, db, sql_calls):
    from api_client import command

    link = post(client, "/notes", title="关联").json()["data"]["id"]
    sql_calls.clear()
    row = post(client, "/tasks", title="  事项  ", note_ids=[link]).json()["data"]
    path = "/api/v1/tasks/" + row["id"]
    reads = []

    def check(item, *, changed=True):
        assert sum("FROM task_note_links" in q and "task_note_links.is_broken" in q
                   for q in sql_calls) == 1
        reads.append((
            sum(q.startswith("SELECT tasks.") and "tasks.description" in q for q in sql_calls),
            sum(q.startswith("SELECT business_events.id ") for q in sql_calls),
            changed,
        ))
        current = client.get(path).json()["data"]
        assert {k: v for k, v in item.items() if k not in ("event_id", "note_task_counts")} == {
            k: v for k, v in current.items() if k not in ("as_of", "today", "timezone")
        }
        with db.engine.connect() as conn:
            assert item["event_id"] == conn.execute(select(events.c.id).where(
                events.c.entity_type == "task", events.c.entity_id == item["id"],
                events.c.epoch == client.epoch, events.c.after_revision == item["revision"],
            )).scalar_one()
        return item

    def send(row, method, suffix, changed=True, **values):
        sql_calls.clear()
        payload = command(row, **values)
        response = client.request(method, path + suffix, json=payload)
        assert response.is_success, response.text
        result = check(response.json()["data"], changed=changed)
        assert (result["event_id"] != row["event_id"]) is changed
        assert client.request(method, path + suffix, json=payload).json()["data"] == result
        return result

    check(row)
    row = send(row, "PUT", "", title="  事项  ", changed=False)
    row = send(row, "PATCH", "", fields=dict(description="补充", remark="记录", priority="high"))
    row = send(row, "PUT", "/completion", completed=True)
    row = send(row, "PUT", "/completion", completed=True, changed=False)
    row = send(row, "POST", "/undo", event_id=row["event_id"])
    row = send(row, "POST", "/cancel", reason="以后再做")
    for suffix in ("/reopen", "/delete", "/restore"):
        row = send(row, "POST", suffix)
    assert all(rows == 1 and lookup == int(not changed) for rows, lookup, changed in reads), reads


def test_task_links(db):
    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers["x-csrf-token"] = boot["csrf_token"]
        epoch = boot["library_epoch"]

        def send(method, path, data, status=200):
            payload = {"operation_id": uid(), "library_epoch": epoch, **data}
            resp = client.request(method, "/api/v1/" + path, json=payload)
            assert resp.status_code == status, (path, resp.status_code)
            return resp.json()["data" if status == 200 else "error"]

        def get(path):
            resp = client.get("/api/v1/" + path)
            assert resp.status_code == 200, resp.status_code
            return resp.json()["data"]

        a, b, c, d = sorted(send("POST", "notes", {"title": x})["id"] for x in "ABCD")
        fields = dict(title="task", description="", plan_kind="none", plan_start=None,
                      due_date="2026-12-16")
        task = send("POST", "tasks", {**fields, "note_ids": [c, a, b, b]})
        path = "tasks/" + task["id"]
        completion = path + "/completion"
        before = snapshot(db)
        legacy = {"expected_revision": "1"}
        # 旧首页第一笔失败即中止，独立直调另测。
        send("PUT", path, {**legacy, **fields, "note_ids": [a]}, 409)
        assert before == snapshot(db)
        send("PUT", completion, {**legacy, "completed": True}, 409)
        assert before == snapshot(db)
        send("POST", path + "/delete", legacy, 409)
        for ids in ([], [a], [a, b], [a, b, d], None):
            send("PUT", path, {**origin(task), "title": "bad", "note_ids": ids},
                 422 if ids is None else 409)
        assert before == snapshot(db)
        row = next(t for t in get("tasks")["items"] if t["id"] == task["id"])
        assert row["note_ids"] == [a, b, c] and row["completed_at"] is None
        req = {**origin(row), "completed": True, "operation_id": uid()}
        done = send("PUT", completion, req)
        assert done["revision"] == "2" and done["note_ids"] == [a, b, c]
        after = snapshot(db)
        assert send("PUT", completion, req) == done
        assert send("PUT", completion, {**req, "edit_token": done["edit_token"]}, 409)[
            "code"
        ] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        assert after == snapshot(db)
        assert send("PUT", completion, {**origin(done), "completed": True}) == done
        send("PUT", completion, {"expected_revision": "2", "completed": False}, 409)
        opened = send("PUT", completion, {**origin(done), "completed": False})
        assert opened["revision"] == "3"
        with db.engine.connect() as conn:
            facts = conn.execute(select(events).where(events.c.entity_id == task["id"])
                                 .order_by(events.c.after_revision)).mappings().all()
            assert [f["action"] for f in facts] == ["create", "complete", "reopen"]
            assert all(str(f["due_date"]) == fields["due_date"] for f in facts[1:])
        assert done["completed_at"] and opened["completed_at"] is None
        assert get(path)["edit_token"] == opened["edit_token"]
        assert send("PUT", completion, req) == done
        assert get(path)["revision"] == "3"
        edited = send("PUT", path, {**origin(opened), "description": "updated"})
        assert edited["note_ids"] == [a, b, c] and edited["title"] == "task"
        assert edited["revision"] == "4"
        before = snapshot(db)
        for method, endpoint, fields in [
            ("PATCH", path, {"fields": {"title": "bad"}}),
            ("PUT", path, {"title": "bad"}),
            ("PUT", completion, {"completed": True}),
        ]:
            for bad in [{"library_id": uid()}, {"library_epoch": uid()},
                        {"edit_token": "wrong"}, {"edit_token": None}]:
                send(method, endpoint, {**origin(edited), **fields, **bad}, 409)
        for data, status in [
            ({"fields": {"title": " "}}, 422),
            ({"fields": {"plan_kind": "week", "plan_start": "2026-12-16"}}, 422),
            ({"add_note_ids": [a], "remove_note_ids": [a]}, 422),
            ({"add_note_ids": [d, uid()], "remove_note_ids": [a]}, 404),
            ({"remove_note_ids": [d]}, 409),
        ]:
            send("PATCH", path, {**origin(edited), **data}, status)
        assert before == snapshot(db)
        changed = send("PATCH", path, {
            **origin(edited), "fields": {"title": "new", "due_date": None},
            "add_note_ids": [d, d], "remove_note_ids": [b, c],
        })
        assert changed["note_ids"] == [a, d] and changed["revision"] == "5"
        assert changed["note_task_counts"] == {a: 1, b: 0, c: 0, d: 1}
        assert changed["due_date"] is None and changed["description"] == "updated"
        noop = send("PATCH", path, {**origin(changed), "add_note_ids": [a]})
        assert noop["revision"] == "5"
        # AC-112 在只读到 A 的另一端仍保留陈旧表单。
        single = send("PATCH", path, {**origin(changed), "remove_note_ids": [d]})
        pair = send("PATCH", path, {**origin(single), "add_note_ids": [b]})
        before = snapshot(db)
        for payload in [origin(single), {"expected_revision": single["revision"]}]:
            err = send("PUT", path, {**payload, "title": "stale", "note_ids": [a]}, 409)
            assert err["code"] == "REVISION_CONFLICT"
        assert before == snapshot(db) and get(path)["note_ids"] == [a, b]
        old = {"expected_revision": pair["revision"]}
        send("PUT", path, {**old, "note_ids": [a], "title": pair["title"]}, 409)
        assert snapshot(db) == before
        send("PUT", completion, {**old, "completed": True}, 409)
        assert snapshot(db) == before
        command = {**origin(get(path)), "completed": True, "operation_id": uid()}
        done = send("PUT", completion, command)
        frozen = snapshot(db)
        assert send("PUT", completion, command) == done
        send("PUT", completion, {**command, "operation_id": uid()}, 409)
        assert snapshot(db) == frozen
        assert done["note_ids"] == [a, b] and done["revision"] == "8"
        with TestClient(create_app(db.config, management=True)) as restart:
            reread = restart.get("/api/v1/" + path).json()["data"]
            assert reread["completed_at"] == done["completed_at"] and reread["note_ids"] == [a, b]


def test_task_availability_and_cursor(db):
    from sqlalchemy import update
    from app.core.types import now
    from app.infrastructure.schema import changes
    from app.infrastructure.uow import internal
    from app.modules.notes.schema import notes
    from app.modules.tasks.schema import tasks, task_links
    from app.modules.tasks.service import set_note_availability, save, note_deleted
    from app.modules.tasks.routes import New

    with TestClient(create_app(db.config, management=True)) as client:
        boot = client.get("/api/v1/bootstrap").json()["data"]
        client.headers["x-csrf-token"] = boot["csrf_token"]
        epoch = boot["library_epoch"]

        def note(title):
            return client.post("/api/v1/notes", json={
                "operation_id": uid(), "library_epoch": epoch, "title": title, "markdown": title
            }).json()["data"]["id"]

        a, b, c = sorted(note(x) for x in "ABC")
        pair = internal(db, epoch, lambda tx: save(tx, New(
            operation_id=uid(), library_epoch=epoch, title="AI source", note_ids=[a, b, a]
        )))
        tid = pair["id"]
        path = "/api/v1/tasks/" + tid

        def detail():
            return client.get(path).json()["data"]

        def patch(**data):
            return client.patch(path, json={
                **origin(detail()), "operation_id": uid(), **data
            }).json()["data"]

        def transition(ids, state):
            def perform(tx):
                with set_note_availability(tx, ids, state == "active"):
                    tx.conn.execute(update(notes).where(notes.c.id.in_(ids)).values(state=state))
                    if state == "deleting":
                        for nid in ids:
                            note_deleted(tx, nid)
                            tx.change("note", nid, 0, "delete")
            internal(db, epoch, perform)

        def facts():
            with db.engine.connect() as conn:
                return (
                    conn.execute(select(events.c.delta).where(events.c.entity_id == tid)
                                 .order_by(events.c.after_revision)).scalars().all(),
                    conn.execute(select(changes.c.revision).where(changes.c.entity_id == tid)
                                 .order_by(changes.c.seq)).scalars().all(),
                )

        def reverse(nid):
            return client.get("/api/v1/tasks?note_id=" + nid).json()["data"]["total"]

        def bodies():
            with db.engine.connect() as conn:
                return conn.execute(select(notes.c.id, notes.c.markdown, notes.c.content_hash)
                                    .where(notes.c.id.in_([a, b])).order_by(notes.c.id)).all()

        original = bodies()
        with db.engine.begin() as conn:
            conn.execute(update(notes).where(notes.c.id == b).values(state="trashed"))
            conn.execute(update(notes).where(notes.c.id == a).values(archived_at=now()))
            assert not conn.scalar(select(task_links.c.is_broken).where(task_links.c.note_id == b))
        edges = detail()["note_links"]
        assert edges[0]["archived"] and not edges[0]["is_broken"]
        assert edges[1]["reason"] == "trashed" and edges[1]["is_broken"]
        with db.engine.begin() as conn:
            conn.execute(update(task_links).where(task_links.c.note_id == b).values(is_broken=True))
        assert detail()["note_links"] == edges
        with db.engine.begin() as conn:
            conn.execute(update(task_links).where(task_links.c.note_id == b).values(is_broken=False))
        before = snapshot(db)
        assert client.put(path, json={**origin(detail()), "operation_id": uid(),
                          "title": "bad", "note_ids": [a]}).status_code == 409
        assert snapshot(db) == before
        assert patch(fields={"title": "renamed"})["note_links"] == edges
        transition([b], "active")
        assert not detail()["note_links"][1]["is_broken"]
        assert facts()[1] == [1, 2, 3] and reverse(a) == reverse(b) == 1
        for rev, state in [(4, "trashed"), (5, "active"), (6, "trashed")]:
            transition([a, b], state)
            delta, revisions = facts()
            assert revisions == list(range(1, rev + 1)) and len(delta) == rev
            assert len(delta[-1]["availability"]) == 2
            transition([a, b], state)
            assert facts() == (delta, revisions)
        assert patch(remove_note_ids=[b])["note_task_counts"][b] == 0
        transition([a, b], "active")
        transition([b], "deleting")
        internal(db, epoch, lambda tx: note_deleted(tx, b))
        assert detail()["note_ids"] == [a] and reverse(a) == 1 and reverse(b) == 0
        assert facts()[1] == list(range(1, 9)) and bodies() == original
        assert detail()["title"] == "renamed" and detail()["completed_at"] is None

        # 同时刻按 ID 续页。无关笔记创建不能改变任务游标。
        stamp = now()
        ids = sorted(uid() for _ in range(101))
        with db.engine.begin() as conn:
            conn.execute(tasks.insert(), [
                dict(id=id, library_id=boot["library_id"], title="Cursor C++", description="",
                     plan_kind="none", revision=1, created_at=stamp, updated_at=stamp) for id in ids
            ])
        params = dict(q="cursor C++", limit=100)
        first = client.get("/api/v1/tasks", params=params).json()["data"]
        assert first["total"] == 101 and len(first["items"]) == 100
        assert first["has_more"] and len(first["next_cursor"]) < 400
        note("unrelated")
        params["cursor"] = first["next_cursor"]
        last = client.get("/api/v1/tasks", params=params).json()["data"]
        assert not last["has_more"] and [r["id"] for r in first["items"] + last["items"]] == ids
        patch(add_note_ids=[c])
        assert client.get("/api/v1/tasks", params=params).status_code == 409
        transition([a, c], "trashed")
        # 两个回收组依次确认，同一事务只产生一个任务事件及同步变更。
        def expire(tx):
            for nid in (c, a):
                with set_note_availability(tx, [nid], False):
                    tx.conn.execute(update(notes).where(notes.c.id == nid).values(state="deleting"))
                    note_deleted(tx, nid)
                    tx.change("note", nid, 0, "delete")

        internal(db, epoch, expire)
        delta, revisions = facts()
        assert revisions == list(range(1, 12)) and len(delta) == 11
        assert delta[-1]["availability"] == [
            {"note_id": nid, "before": "trashed", "after": "deleted"} for nid in (a, c)
        ]
        assert {e["reason"] for e in detail()["note_links"]} == {"deleted"}
        internal(db, epoch, lambda tx: note_deleted(tx, a))
        assert detail()["revision"] == "11"


def test_task_ai_sources_and_racing_edits(client, db):
    """只提供合成的已完成分析和引用，调用真实确认入口，不运行模型。"""
    from concurrent.futures import ThreadPoolExecutor
    from app.core.types import now, digest
    from app.modules.ai.schema import requests, citations
    from app.modules.notes.schema import notes

    def post(path, **payload):
        return client.post("/api/v1/" + path, json={
            "operation_id": uid(), "library_epoch": client.epoch, **payload
        }).json()["data"]

    ids = sorted(post("notes", title=x)["id"] for x in "ABC")
    rid = uid()
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        scope = {"kind": "all"}
        conn.execute(requests.insert().values(
            id=rid, library_id=lib["id"], epoch=client.epoch, provider_id=uid(),
            provider_revision=1, kind="analysis", scope_json=scope, scope_hash=digest(scope),
            state="completed", dispatch_state="completed", question="", job_id=uid(),
            session_id=uid(), created_at=now(),
            result_json={"action_items": [{"title": "review", "quote": "AB"}]},
        ))
        for i, nid in enumerate(ids[:2]):
            n = conn.execute(select(notes).where(notes.c.id == nid)).mappings().one()
            conn.execute(citations.insert().values(
                request_id=rid, evidence_id=str(i), note_id=nid, source_revision=n["revision"],
                content_hash=n["content_hash"], title=n["title"], path_json=[], excerpt="",
                anchor="", state="active",
            ))
    action = f"ai/requests/{rid}/actions"
    created = post(action, kind="task")
    assert not created["already_created"] and post(action, kind="task")["already_created"]
    path = "/api/v1/tasks/" + created["id"]
    row = client.get(path).json()["data"]
    assert row["note_ids"] == ids[:2]

    def add():
        return client.patch(path, json={
            **origin(row), "operation_id": uid(), "add_note_ids": [ids[2]],
        }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(add) for _ in range(2)]
        assert sorted(r.result() for r in results) == [200, 409]
    row = client.get(path).json()["data"]
    assert row["revision"] == "2" and row["note_ids"] == ids


def test_task_casefold_pages(client, db):
    from app.core.types import now
    from app.modules.tasks.schema import tasks

    pairs = [("Straße", "STRASSE"), ("ﬃ", "ffi"), ("Σ", "ς"), ("İ", "i\u0307"), ("µ", "μ")]
    terms = [term for pair in pairs for term in pair] + ["i", "e", "é", "ß", "σ"]
    stamp = now()
    ids = sorted(uid() for _ in terms)
    # 同时刻、跨标题与说明，另测部分展开、组合点、重音不折叠与空匹配。
    rows = [
        dict(id=tid, title="fold " + term, description="suffix", plan_kind="none",
             revision=1, created_at=stamp, updated_at=stamp)
        for tid, term in zip(ids, terms)
    ]
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        conn.execute(tasks.insert().values(library_id=lid), rows)
    for needle in terms + ["ss", "ff", "STRASSE suffix", "absent"]:
        q = "fold " + needle
        expected = [r["id"] for r in rows
                    if q.casefold() in (r["title"] + " " + r["description"]).casefold()]
        params = {"q": q, "limit": 1}
        actual = []
        for _ in range(len(expected) + 1):
            response = client.get("/api/v1/tasks", params=params)
            assert response.status_code == 200
            page = response.json()["data"]
            assert page["total"] == len(expected)
            actual.extend(r["id"] for r in page["items"])
            if not page["has_more"]:
                break
            params["cursor"] = page["next_cursor"]
        assert actual == expected and not page["has_more"]


def test_task_snapshot_proofs(client, db):
    from sqlalchemy import event
    from app.infrastructure.edit import proof_factory
    from app.modules.tasks.links import task_proof, signed_rows
    from app.modules.tasks.schema import tasks

    def create(path, **fields):
        return client.post("/api/v1/" + path, json={
            "operation_id": uid(), "library_epoch": client.epoch, **fields
        }).json()["data"]

    ids = sorted(create("notes", title=x)["id"] for x in "AB")
    rows = [create("tasks", title="proof sample", note_ids=ids) for _ in range(2)]
    calls = []

    def observe(conn, cursor, statement, parameters, context, many):
        if "library_heads.authorization_version" in statement:
            calls.append(parameters)

    with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        library = db.identity(conn)
        batch = conn.execute(select(tasks).where(
            tasks.c.id.in_([r["id"] for r in rows])
        )).mappings().all()
        event.listen(conn, "before_cursor_execute", observe)
        assert signed_rows(db, conn, library, []) == [] and not calls
        signed = signed_rows(db, conn, library, batch)
        assert len(calls) == 1
        for row, result in zip(batch, signed):
            sign = proof_factory(db, conn, library)
            assert result["edit_token"] == task_proof(conn, library["id"], row, sign)["edit_token"]
        assert len(calls) == 3

    page = client.get("/api/v1/tasks", params={"note_id": ids[0]}).json()["data"]
    tokens = {r["id"]: r["edit_token"] for r in page["items"]}
    assert len(set(tokens.values())) == 2
    for row in rows:
        detail = client.get("/api/v1/tasks/" + row["id"]).json()["data"]
        assert tokens[row["id"]] == detail["edit_token"] == row["edit_token"]
    before = snapshot(db)
    wrong = {**origin(rows[0]), "edit_token": rows[1]["edit_token"]}
    result = client.put("/api/v1/tasks/" + rows[0]["id"] + "/completion", json={
        **wrong, "operation_id": uid(), "completed": True,
    })
    assert result.status_code == 409 and result.json()["error"]["code"] == "EDIT_TOKEN_INVALID"
    assert before == snapshot(db)


def test_task_han_casefold_invariant():
    # 预筛依赖每个输出汉字有唯一原像，且相邻输出中间没有被折叠为空的字符。
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        char = chr(code)
        folded = char.casefold()
        assert folded
        if folded != char:
            assert not any("\u4e00" <= c <= "\u9fff" for c in folded)


def test_task_han_pages(client, db):
    from app.core.types import now
    from app.modules.tasks.schema import tasks, task_links

    nid = client.post("/api/v1/notes", json={
        "operation_id": uid(), "library_epoch": client.epoch, "title": "关联样本"
    }).json()["data"]["id"]
    stamp = now()
    terms = [("任务项目", "Straße_% ﬃ Σ İ µ")] * 101 + [
        ("任务项目", "不相关"), ("项", "目"), ("任务", "项目 STRASSE_%"),
        ("𠀀", "ß"), ("一" * 16 + "甲", ""), ("一" * 16 + "乙", ""),
    ]
    rows = [
        dict(id=uid(), title=title, description=description, plan_kind="none",
             revision=1, created_at=stamp, updated_at=stamp)
        for title, description in terms
    ]
    with db.engine.begin() as conn:
        lid = db.identity(conn)["id"]
        conn.execute(tasks.insert().values(library_id=lid), rows)
        conn.execute(task_links.insert(), [
            dict(task_id=r["id"], note_id=nid, is_broken=False) for r in rows[:101]
        ])
    for q, linked in [
        ("任务项目 STRASSE_%", False), ("项目 strasse_% FFI ς i\u0307 μ", False),
        ("项目", True), ("项 目", False), ("任务 项目", False), ("项目不存在", False),
        ("𠀀 SS", False), ("一" * 16 + "乙", False),
    ]:
        expected = sorted(r["id"] for r in (rows[:101] if linked else rows)
                          if q.casefold() in (r["title"] + " " + r["description"]).casefold())
        params = {"q": q, "limit": 100}
        if linked:
            params["note_id"] = nid
        for start in range(0, max(1, len(expected)), 100):
            response = client.get("/api/v1/tasks", params=params)
            assert response.status_code == 200
            page = response.json()["data"]
            assert page["total"] == len(expected)
            assert [r["id"] for r in page["items"]] == expected[start:start + 100]
            assert page["has_more"] == bool(page["next_cursor"]) == (start + 100 < len(expected))
            params["cursor"] = page["next_cursor"]


def test_availability_rollback_after_first_chunk(client, db):
    import pytest
    from sqlalchemy import event, update
    from app.core.types import now
    from app.infrastructure.schema import changes
    from app.infrastructure.uow import internal
    from app.modules.notes.schema import notes
    from app.modules.tasks.schema import tasks, task_links
    from app.modules.tasks.service import set_note_availability

    row = post(client, "/notes", title="links").json()["data"]
    nid, ids = row["id"], sorted(uid() for _ in range(260))
    with db.engine.begin() as conn:
        conn.execute(tasks.insert(), [
            dict(id=tid, library_id=row["library_id"], title="T", description="", plan_kind="none",
                 revision=1, created_at=now(), updated_at=now()) for tid in ids
        ])
        conn.execute(task_links.insert(), [
            dict(task_id=tid, note_id=nid, is_broken=False) for tid in ids
        ])

    def trash(tx):
        with set_note_availability(tx, [nid], False):
            tx.conn.execute(update(notes).where(notes.c.id == nid).values(state="trashed"))

    writes = 0

    def interrupt(conn, cursor, statement, parameters, context, many):
        nonlocal writes
        if context.isinsert and context.compiled.statement.table is changes:
            writes += len(context.compiled_parameters)
            if writes > 256:
                raise RuntimeError("interrupt changes")

    before = snapshot(db)
    event.listen(db.engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="interrupt changes"):
            internal(db, client.epoch, trash)
    finally:
        event.remove(db.engine, "before_cursor_execute", interrupt)
    assert snapshot(db) == before
    internal(db, client.epoch, trash)
    with db.engine.connect() as conn:
        assert list(conn.scalars(select(changes.c.entity_id).where(
            changes.c.entity_type == "task"
        ).order_by(changes.c.seq))) == ids
        facts = conn.execute(select(tasks.c.revision, tasks.c.updated_at, events.c.effective_at)
                             .join(events, events.c.entity_id == tasks.c.id)).all()
        assert len(facts) == len(ids)
        assert all(rev == 2 and updated == stamp for rev, updated, stamp in facts)
