from datetime import timedelta
from sqlalchemy import select
from app.core.types import uid
from app.infrastructure.schema import jobs
from app.modules.ai.schema import requests, sessions
from test_notes import post
from ai_commands import confirmed_post, enable


def add_history(conn, rows):
    template = conn.execute(select(jobs).where(jobs.c.id == rows[0]["job_id"])).mappings().one()
    owners = []
    for row in rows:
        row["job_id"] = uid()
        owners.append(dict(template, id=row["job_id"], dedupe_key=uid(), state="succeeded",
                           payload_json={"request_id": row["id"]}))
    conn.execute(jobs.insert(), owners)
    conn.execute(requests.insert(), rows)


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
