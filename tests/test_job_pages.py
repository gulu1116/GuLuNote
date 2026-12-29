"""The settings page polls this endpoint even while the history is growing."""

from datetime import timedelta

from sqlalchemy import event, update

from app.core.types import iso, now, uid
from app.infrastructure.pagination import page
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.schema import jobs
from app.modules.ai.schema import requests
from test_notes import post


def seed_jobs(db, kinds):
    stamp = now()
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        common = dict(library_id=lib["id"], epoch=lib["epoch"])
        rows, questions = [], []
        for i, kind in enumerate(kinds):
            jid, rid = uid(), uid()
            created = stamp - timedelta(seconds=i // 3)
            rows.append(dict(
                **common, id=jid, type=kind, payload_version=1, payload_json={"request_id": rid},
                dedupe_key=jid, state="pending", phase="queued", attempt=0, max_attempts=1,
                run_after=stamp, cancel_requested=False, progress_current=0, progress_total=1,
                created_at=created,
            ))
            if kind in ("ai_question", "ai_analysis"):
                questions.append(dict(
                    **common, id=rid, job_id=jid, session_id=uid(), provider_id=uid(),
                    provider_revision=1, kind=kind[3:], scope_hash="0" * 64,
                    scope_json={"note_ids": [uid()]}, state="queued", dispatch_state="new",
                    question=f"{i}." + "问题" * 60, created_at=created,
                ))
        conn.execute(jobs.insert(), rows)
        if questions:
            conn.execute(requests.insert(), questions)
    return rows, questions


def test_job_pages_keep_order_summary_cursor_and_cancellation(client, db):
    from sqlalchemy import delete

    assert client.get("/api/v1/jobs").json()["data"] == {
        "items": [], "has_more": False, "next_cursor": None,
    }
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    rows, questions = seed_jobs(db, [
        "ai_analysis", "provider_test", "ai_question", "provider_test",
        "ai_question", "delete", "ai_question", "delete",
    ])
    with db.engine.begin() as conn:
        conn.execute(update(jobs).where(jobs.c.id == rows[1]["id"]).values(
            payload_json={"provider_id": provider["id"], "agent_test": True}))
        conn.execute(delete(requests).where(requests.c.id == questions[2]["id"]))
        conn.execute(update(jobs).where(jobs.c.id == rows[-2]["id"]).values(epoch=uid()))
        conn.execute(update(jobs).where(jobs.c.id == rows[-1]["id"]).values(library_id=uid()))
    expected = []
    summaries = [
        "笔记分析：" + questions[0]["question"][:100], "知识库能力测试：模拟",
        "问答：" + questions[1]["question"][:100], "连接测试：已删除的服务", "问答：已失效的资料", None,
    ]
    for i, (row, title) in enumerate(zip(rows[:6], summaries, strict=True)):
        item = {k: row[k] for k in ("id", "type", "state", "phase")}
        item.update(created_at=iso(row["created_at"]), last_error=None, result_json=None)
        if title:
            item["summary"] = title
        if i == 0:
            item["result_url"] = "/notes/" + questions[0]["scope_json"]["note_ids"][0] + "?analysis=1"
        expected.append(item)
    expected.sort(key=lambda r: r["id"])
    expected.sort(key=lambda r: r["created_at"], reverse=True)
    secret = session_secret(db.config.root)
    cursor = None
    for _ in range(3):
        params = {"limit": 2, "cursor": cursor or ""}
        result = client.get("/api/v1/jobs", params=params).json()["data"]
        assert result == page(expected, cursor, 2, "jobs", secret)
        cursor = result["next_cursor"]
    assert cursor is None
    assert client.get("/api/v1/jobs?cursor=invalid").status_code == 422
    assert client.get("/api/v1/jobs?limit=101").status_code == 422
    assert post(client, "/jobs/" + rows[0]["id"] + "/cancel").is_success
    fresh = client.get("/api/v1/jobs").json()["data"]["items"]
    assert next(item for item in fresh if item["id"] == rows[0]["id"])["state"] == "cancelled"


def test_job_poll_reads_only_one_page(client, db):
    seed_jobs(db, ["ai_question"] * 105)
    engine = client.app.state.db.engine
    statements = []

    def count(conn, cursor, sql, *args):
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", count)
    try:
        first = client.get("/api/v1/jobs?limit=100").json()["data"]
        assert len(first["items"]) == 100 and first["has_more"]
        assert len(statements) <= 3
        statements.clear()
        second = client.get("/api/v1/jobs", params={"cursor": first["next_cursor"], "limit": 100})
        assert len(second.json()["data"]["items"]) == 5 and len(statements) <= 3
    finally:
        event.remove(engine, "before_cursor_execute", count)
