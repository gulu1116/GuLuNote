from datetime import timedelta
from sqlalchemy import select
from app.core.types import uid
from app.modules.ai.schema import requests, sessions
from api_client import post
from ai_commands import add_history, confirmed_post, enable


def test_sessions_paginate_all_history_and_filter_accounts(client, db):
    enable(client)
    p = post(client, "/providers", display_name="账号甲", kind="mock").json()["data"]
    p2 = post(client, "/providers", display_name="账号乙", kind="mock").json()["data"]
    first = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, question="早期话题", provider_id=p["id"]).json()["data"]
    with db.engine.begin() as c:
        template = dict(c.execute(select(requests)).mappings().one())
        additions = []
        for i in range(61):
            sid = uid()
            additions.append(
                {
                    **template,
                    "id": uid(),
                    "session_id": sid,
                    "question": f"话题{i}",
                    "created_at": template["created_at"] + timedelta(seconds=i + 1),
                }
            )
            c.execute(
                sessions.insert().values(
                    id=sid,
                    library_id=template["library_id"],
                    epoch=template["epoch"],
                    title=f"话题{i}",
                    updated_at=template["created_at"],
                )
            )
        # A thousand turns in one recent conversation must not consume the list's budget.
        additions += [
            {
                **additions[-1],
                "id": uid(),
                "created_at": template["created_at"] + timedelta(seconds=100 + i),
            }
            for i in range(1001)
        ]
        add_history(c, additions)
    second = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, question="独立账号", provider_id=p2["id"]).json()["data"]
    rows, offset = [], 0
    while offset is not None:
        page = client.get(f"/api/v1/ai/sessions?limit=20&offset={offset}").json()["data"]
        rows.extend(page["items"])
        offset = page["next_offset"]
    assert len(rows) == len({r["id"] for r in rows}) == 63
    assert rows[0]["count"] == 1002
    assert any(r["id"] == first["session_id"] for r in rows)
    assert (
        client.get(f"/api/v1/ai/sessions?provider_id={p2['id']}").json()["data"]["items"][0]["id"]
        == second["session_id"]
    )
    assert (
        client.get("/api/v1/ai/sessions?q=早期").json()["data"]["items"][0]["id"]
        == first["session_id"]
    )
    assert not client.get("/api/v1/ai/sessions?q=%").json()["data"]["items"]
    assert not client.get("/api/v1/ai/sessions?workflow=weekly").json()["data"]["items"]
    assert client.get("/api/v1/ai/sessions?offset=-1").status_code == 422


def test_history_orders_tied_visible_keys_before_reading_answers(client, db, sql_calls):
    from app.infrastructure.schema import jobs

    enable(client)
    provider = post(client, "/providers", display_name="测试", kind="mock").json()["data"]
    original = confirmed_post(client, "/ai/questions", scope={"kind": "all"},
                              question="历史", provider_id=provider["id"]).json()["data"]
    with db.engine.begin() as conn:
        template = conn.execute(select(requests)).mappings().one()
        ids = sorted(uid() for _ in range(9))
        copies = [dict(template, id=id, question=str(i), session_id=uid()) for i, id in enumerate(ids)]
        add_history(conn, copies)
        # Same timestamp. Three newer rows must consume neither a slot nor the extra key.
        conn.execute(jobs.update().where(jobs.c.id == copies[8]["job_id"]).values(epoch=uid()))
        conn.execute(jobs.update().where(jobs.c.id == copies[6]["job_id"]).values(
            payload_json={"request_id": ids[5]}))
        conn.execute(sessions.insert().values(id=copies[4]["session_id"], epoch=template["epoch"],
                                              library_id=uid(), title="外库", updated_at=template["created_at"]))
    visible = sorted([original["request_id"], *(ids[i] for i in (0, 1, 2, 3, 5, 7))])
    expected = [client.get("/api/v1/ai/requests/" + id).json()["data"] for id in visible]
    url = "/api/v1/ai/history?limit=3"
    for i, start in enumerate((4, 1, 0)):
        sql_calls.clear()
        page = client.get(url).json()["data"]
        cursor = visible[start] if start else None
        assert page == {"items": expected[start:len(expected) - 3 * i], "next_before": cursor}
        assert sum("FROM ai_requests" in q for q in sql_calls) == 1 + bool(i)
        url = "/api/v1/ai/history?limit=3&before_id=" + str(cursor)
    for id in (ids[4], ids[6], ids[8]):
        assert client.get("/api/v1/ai/history?before_id=" + id).status_code == 404


def test_history_pagination_and_provider_scope_fences(client, db):
    enable(client)
    p = post(client, "/providers", display_name="账号甲", kind="mock").json()["data"]
    p2 = post(client, "/providers", display_name="账号乙", kind="mock").json()["data"]
    first = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, question="问题", provider_id=p["id"]).json()["data"]
    with db.engine.begin() as c:
        template = dict(c.execute(select(requests)).mappings().one())
        add_history(
            c,
            [
                {
                    **template,
                    "id": uid(),
                    "question": f"第{i}轮",
                    "created_at": template["created_at"] + timedelta(seconds=i + 1),
                }
                for i in range(60)
            ],
        )
    page = client.get(f"/api/v1/ai/history?session_id={first['session_id']}").json()["data"]
    assert len(page["items"]) == 50 and page["items"][-1]["question"] == "第59轮"
    older = client.get(
        f"/api/v1/ai/history?session_id={first['session_id']}&before_id={page['next_before']}"
    ).json()["data"]
    assert len(older["items"]) == 11 and older["items"][0]["question"] == "问题"
    assert older["next_before"] is None
    assert not ({r["id"] for r in page["items"]} & {r["id"] for r in older["items"]})
    mismatch = confirmed_post(
        client,
        "/ai/questions", scope={"kind": "all"},
        question="追问",
        provider_id=p2["id"],
        session_id=first["session_id"],
    )
    assert mismatch.status_code == 409 and mismatch.json()["error"]["code"] == "SCOPE_CHANGED"
    second = confirmed_post(client, "/ai/questions", scope={"kind": "all"}, question="新账号问答", provider_id=p2["id"]).json()[
        "data"
    ]
    assert second["session_id"] != first["session_id"]
    assert (
        client.get(
            f"/api/v1/ai/history?session_id={second['session_id']}&before_id={first['request_id']}"
        ).status_code
        == 404
    )


def test_question_submission_fences_the_visible_configuration(client):
    enable(client)
    p = post(client, "/providers", display_name="模型版本", kind="mock").json()["data"]
    response = confirmed_post(
        client,
        "/ai/questions", scope={"kind": "all"},
        question="不可静默更换配置",
        provider_id=p["id"],
        expected_provider_revision="2",
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PROVIDER_CHANGED"
    assert not client.get("/api/v1/ai/sessions").json()["data"]["items"]
    assert (
        confirmed_post(
            client,
            "/ai/questions", scope={"kind": "all"},
            question="正确配置",
            provider_id=p["id"],
            expected_provider_revision="1",
        ).status_code
        == 202
    )


def test_rename_reads_one_owned_turn_and_optional_title_together(client, db, sql_calls):
    from app.infrastructure.schema import jobs
    from test_job_pages import seed_jobs

    _, turns = seed_jobs(db, ["ai_question"] * 4)
    sid, foreign, stale, unrelated = [r["session_id"] for r in turns]
    row = turns[0]
    current = dict(library_id=row["library_id"], epoch=row["epoch"])
    with db.engine.begin() as conn:
        conn.execute(sessions.insert(), [
            dict(current, id=foreign, library_id=uid(), title="外库", updated_at=row["created_at"]),
            dict(current, id=stale, epoch=uid(), title="未知世代", updated_at=row["created_at"]),
        ])
        conn.execute(jobs.update().where(jobs.c.id == turns[-1]["job_id"]).values(
            payload_json={"request_id": uid()}
        ))

    def rename(id, title):
        sql_calls.clear()
        result = client.put(f"/api/v1/ai/sessions/{id}/title", json={
            "title": title, "library_epoch": client.epoch, "operation_id": uid(),
        })
        reads = [q for q in sql_calls if q.startswith("SELECT") and "ai_session_metadata" in q]
        assert len(reads) == 1 and "ai_requests" in reads[0]
        return result

    for title in ("  初次  ", " 改名 🌟 "):
        saved = rename(sid, title)
        assert saved.status_code == 200 and saved.json()["data"] == {"id": sid, "title": title.strip()}
    for id in (foreign, stale, unrelated, uid()):
        blocked = rename(id, "越界")
        assert blocked.status_code == 404 and blocked.json()["error"]["code"] == "NOT_FOUND"
    with db.snapshot() as conn:
        titles = dict(conn.execute(select(sessions.c.id, sessions.c.title)).all())
    assert titles == {sid: "改名 🌟", foreign: "外库", stale: "未知世代"}
    assert client.get("/api/v1/ai/sessions?q=越界").json()["data"]["items"] == []
    assert [r["id"] for r in client.get("/api/v1/ai/sessions").json()["data"]["items"]] == [sid]


def test_session_page_binds_each_filter_and_page_after_reusing_query(client, db):
    from app.infrastructure.schema import jobs
    from test_job_pages import seed_jobs

    _, turns = seed_jobs(db, ["ai_question"] * 4)
    providers = [uid(), uid()]
    with db.engine.begin() as conn:
        for i, r in enumerate(turns):
            prompt = ("话题!%_/甲", "话题!%_/乙", "话题!%_/甲", "话题!xyz/甲")[i]
            conn.execute(requests.update().where(requests.c.id == r["id"]).values(
                question=prompt, provider_id=providers[i % 2],
            ))
            conn.execute(jobs.update().where(jobs.c.id == r["job_id"]).values(
                payload_json=dict(request_id=r["id"], workflow="general" if i % 2 else "compare"),
            ))

    def page(index, term, **fields):
        params = dict(q=term, provider_id=providers[index],
                      workflow="general" if index else "compare", **fields)
        data = client.get("/api/v1/ai/sessions", params=params).json()["data"]
        return [r["id"] for r in data["items"]], data["next_offset"]

    first, offset = page(0, " !%_/甲 ", limit=1)
    assert offset == 1
    assert page(1, "!%_/乙", limit=2) == ([turns[1]["session_id"]], None)
    assert page(1, "!%_/甲", limit=2) == ([], None)
    last, offset = page(0, "!%_/甲", limit=1, offset=offset)
    assert offset is None and sorted(first + last) == sorted(r["session_id"] for r in turns[::2])
