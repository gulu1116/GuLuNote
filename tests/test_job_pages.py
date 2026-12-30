"""The settings page polls this endpoint even while the history is growing."""

from datetime import timedelta

from sqlalchemy import event, update

from app.core.types import iso, now, uid
from app.infrastructure.runtime_gate import session_secret
from app.infrastructure.schema import jobs
from app.modules.ai.schema import requests
from api_client import post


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


def test_job_details_and_cancellation_read_separate_payloads_and_recheck_library(client, db, sql_calls):
    from api_client import API, data

    rows, _ = seed_jobs(db, ["thumbnail", "delete", "asset_delete", "provider_test", "export"])
    paths = ["/jobs/" + row["id"] for row in rows]
    active, deletion, old_epoch, other, terminal = paths
    with db.engine.begin() as conn:
        for row, values in zip(rows, (
            dict(result_json={"result": "保留"}, progress_current=2, progress_total=7),
            {}, dict(epoch=uid()), dict(library_id=uid()), dict(state="succeeded", phase="completed"),
        ), strict=True):
            if values:
                conn.execute(update(jobs).where(jobs.c.id == row["id"]).values(**values))

    for path in (old_epoch, other, "/jobs/" + uid()):
        assert client.get(API + path).status_code == post(client, path + "/cancel").status_code == 404
    assert not data(client.get(API + deletion))["can_cancel"]
    denied = post(client, deletion + "/cancel")
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "CANCEL_NOT_ALLOWED"
    for path, state in ((active, "cancelled"), (active, "cancelled"), (terminal, "succeeded")):
        sql_calls.clear()
        assert data(post(client, path + "/cancel")) == {"job_id": path.split("/")[-1], "state": state}
        assert not any("jobs.result_json" in q for q in sql_calls)

    sql_calls.clear()
    assert data(client.get(API + active)) == dict(
        id=rows[0]["id"], state="cancelled", phase="queued", attempt=0, last_error=None,
        result_json={"result": "保留"}, current="2", total="7", can_cancel=False,
    )
    assert not any("jobs.payload_json" in q for q in sql_calls)


def test_offset_and_seek_cursors_match_v088_wire_format(db):
    from datetime import datetime
    from hashlib import sha256

    import pytest
    from sqlalchemy import literal, select

    from app.core.errors import Problem
    from app.infrastructure.pagination import query_page
    from app.modules.search.cursor import decode, encode

    # Byte-for-byte fixtures generated with v0.8.8 and a synthetic key.
    secret = bytes(range(32))
    query = select(literal(1).label("n")).union_all(select(literal(2)), select(literal(3)))
    with db.engine.connect() as conn:
        first = query_page(conn, query, None, 2, "中文", secret)["next_cursor"]
        assert sha256(first.encode()).hexdigest() == (
            "db5a17adca4ea664f76c362b6436bcfb9a0558bd703592bd98f28e395d35dad9"
        )
        assert query_page(conn, query, first, 2, "中文", secret) == {
            "items": [{"n": 3}], "next_cursor": None, "has_more": False,
        }
        with pytest.raises(Problem) as stale:
            query_page(conn, query, first, 2, "其他", secret)
        assert (stale.value.code, stale.value.status, stale.value.message) == (
            "SEARCH_CHANGED", 409, "列表或筛选条件已变化，请重新查询"
        )

    row = {"updated_at": "2026-01-02T03:04:05.123456Z", "id": "item"}
    for rank, fingerprint in [
        (None, "07eef58e3cb59828b6e17813e8b660e697e803af29754d0af283ae0d609c98b2"),
        (3, "440e7e67a634fa0d40988ed541dd5312eca8460843cb01a82011fa890ab933c9"),
    ]:
        token = encode(secret, "中文", row if rank is None else dict(row, rank=rank))
        assert sha256(token.encode()).hexdigest() == fingerprint
        assert decode(secret, "中文", token) == (rank, datetime(2026, 1, 2, 3, 4, 5, 123456), "item")
        with pytest.raises(Problem) as stale:
            decode(secret, "其他", token)
        assert (stale.value.code, stale.value.status, stale.value.message) == (
            "SEARCH_CHANGED", 409, "内容或筛选已变化，请重新查询"
        )


def test_preview_lengths_count_code_points_but_sessions_search_full_titles(client, db):
    rows, questions = seed_jobs(db, ["ai_question", "ai_analysis", "ai_analysis"])
    text = "𠀀" * 99 + "🙂" + "é" * 27 + "💡" + "后续%_"
    with db.engine.begin() as conn:
        conn.execute(update(requests).values(question=text))
        conn.execute(update(requests).where(requests.c.id == questions[2]["id"]).values(
            scope_json={"note_ids": []}
        ))
    result = client.get("/api/v1/jobs").json()["data"]
    jobs_by_id = {row["id"]: row for row in result["items"]}
    question, analysis, empty = (jobs_by_id[r["id"]] for r in rows)
    assert question["summary"] == "问答：" + text[:100]
    assert analysis["summary"] == "笔记分析：" + text[:100]
    assert analysis["result_url"] == f'/notes/{questions[1]["scope_json"]["note_ids"][0]}?analysis=1'
    assert "result_url" not in empty
    for q in (" ", "后续%_"):
        page = client.get("/api/v1/ai/sessions", params={"q": q}).json()["data"]
        assert [item["title"] for item in page["items"]] == [text[:128]]
    history = client.get("/api/v1/ai/history", params={"session_id": questions[0]["session_id"]})
    assert history.json()["data"]["items"][0]["question"] == text


def test_job_pages_keep_order_summary_cursor_and_cancellation(client, db):
    from sqlalchemy import delete
    from app.infrastructure.pagination import encode_cursor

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
    for offset in range(0, 6, 2):
        params = {"limit": 2, "cursor": cursor or ""}
        result = client.get("/api/v1/jobs", params=params).json()["data"]
        following = offset + 2
        more = following < len(expected)
        token = encode_cursor(secret, {"binding": "jobs", "offset": following}) if more else None
        assert result == {
            "items": expected[offset:following], "next_cursor": token, "has_more": more,
        }
        cursor = result["next_cursor"]
    assert cursor is None
    assert client.get("/api/v1/jobs?cursor=invalid").status_code == 422
    assert client.get("/api/v1/jobs?limit=101").status_code == 422
    assert post(client, "/jobs/" + rows[0]["id"] + "/cancel").is_success
    fresh = client.get("/api/v1/jobs").json()["data"]["items"]
    assert next(item for item in fresh if item["id"] == rows[0]["id"])["state"] == "cancelled"


def test_provider_list_window_and_completed_checks_have_distinct_scopes(client, db):
    from app.modules import features
    from app.modules.tasks.dates import Clock

    a, b = [post(client, "/providers", display_name=k, kind="mock").json()["data"]["id"]
            for k in ("A", "B")]
    checks, _ = seed_jobs(db, ["provider_test"] * 56)
    with db.engine.begin() as conn:
        library = db.identity(conn)
        for i, row in enumerate(checks):
            payload = {"provider_id": a if i < 51 else b, "revision": 1}
            if i < 50:
                payload["agent_test"] = True
            if i == 52:
                payload["revision"] = 2
            state = {50: "succeeded", 51: "pending", 52: "succeeded",
                     53: "succeeded"}.get(i, "failed")
            conn.execute(update(jobs).where(jobs.c.id == row["id"]).values(
                payload_json=payload, state=state, epoch=uid() if i == 53 else library["epoch"],
                created_at=row["created_at"] - timedelta(seconds=i)))
        calls = []
        event.listen(conn, "before_cursor_execute", lambda c, cur, query, *args: calls.append(query))
        assert Clock.read(conn, library).timezone == "Asia/Shanghai"
        assert len(calls) == 1 and "settings" in calls[0]
        calls.clear()
        counts = []
        event.listen(conn, "after_cursor_execute", lambda c, cur, *args: counts.append(cur.rowcount))
        assert features.read(conn, library)[1]["verified"] == [a]
        assert len(calls) == 4
        # One recent completed result per provider and flag, even beyond the management window.
        assert [n for n, sql in zip(counts, calls) if "FROM jobs" in sql] == [3]
    listing = {r["id"]: r for r in client.get("/api/v1/providers").json()["data"]["items"]}
    assert listing[a]["last_test_status"] is None
    assert listing[a]["agent_test_status"] == "failed"
    assert listing[b]["last_test_status"] == "pending"
    assert listing[b]["agent_test_status"] is None


def test_tied_provider_checks_preserve_legacy_flags_and_finished_state(client, db):
    from app.modules import features

    flags = [False, True, None, "false", 0, 1, "", [], {}, [1], {"agent": False}, "missing"]
    ids = [post(client, "/providers", display_name=f"P{i}", kind="mock").json()["data"]["id"]
           for i in range(len(flags))]
    checks, _ = seed_jobs(db, ["provider_test"] * (len(ids) * len(flags)))
    expected, verified = {}, []
    with db.engine.begin() as conn:
        for i, pid in enumerate(ids):
            flags = flags[1:] + flags[:1]
            rows, checks = checks[:len(flags)], checks[len(flags):]
            visible, completed = {}, {}
            for j, row in enumerate(sorted(rows, key=lambda r: r["id"], reverse=True)):
                flag = flags[j]
                payload = {"provider_id": pid, "revision": 1}
                if flag != "missing":
                    payload["agent_test"] = flag
                state = "pending" if j == 0 else ("failed" if (i + j) % 2 else "succeeded")
                conn.execute(update(jobs).where(jobs.c.id == row["id"]).values(
                    payload_json=payload, state=state, created_at=rows[0]["created_at"]))
                agent = bool(payload.get("agent_test"))
                visible.setdefault(agent, state)
                if state != "pending":
                    completed.setdefault(agent, state)
            if completed[False] == "succeeded":
                verified.append(pid)
            expected[pid] = visible[False], visible[True]
        assert 0 < len(verified) < len(ids)
        assert features.read(conn, db.identity(conn))[1]["verified"] == sorted(verified)
    listing = client.get("/api/v1/providers").json()["data"]["items"]
    assert {r["id"]: (r["last_test_status"], r["agent_test_status"]) for r in listing} == expected


def test_job_page_mixes_legacy_provider_flags_without_hydrating_other_payloads(client, db, sql_calls):
    pid = post(client, "/providers", display_name="旧模型", kind="mock").json()["data"]["id"]
    flags = [False, True, None, "false", 0, 1, "", [], {}, [1], {"agent": False}]
    rows, _ = seed_jobs(db, ["provider_test"] * (len(flags) + 2) + ["ai_question", "ai_analysis"])
    expected = {}
    with db.engine.begin() as conn:
        for i, row in enumerate(rows[:-2]):
            payload = {"provider_id": pid}
            if i < len(flags):
                payload["agent_test"] = flags[i]
            elif i == len(flags):
                payload["provider_id"] += " "
            else:
                payload["provider_id"] = uid()
            payload["unused"] = "不应返回" * 10000
            conn.execute(update(jobs).where(jobs.c.id == row["id"]).values(payload_json=payload))
            label = "旧模型" if i <= len(flags) else "已删除的服务"
            prefix = "知识库能力测试：" if payload.get("agent_test") else "连接测试："
            expected[row["id"]] = prefix + label
    sql_calls.clear()
    listing = client.get("/api/v1/jobs").json()["data"]["items"]
    assert len(sql_calls) <= 2
    assert len(listing) == len(rows)
    assert {item["id"]: item["summary"] for item in listing if item["type"] == "provider_test"} == expected
    assert "不应返回" not in str(listing)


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
