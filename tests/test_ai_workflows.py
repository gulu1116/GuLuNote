from datetime import timedelta
from sqlalchemy import select, update
from app.core.types import uid, now
from app.infrastructure.schema import jobs
from app.modules.ai.schema import rules
from app.modules.ai import service
from app.worker.main import run_once
from test_notes import post
from test_readable_history import enable, send
from test_object_fields import command
from test_workspace import batch, preview


def rule_setup(client, db, mode="suggest", limit=20):
    enable(client)
    roots = {
        s["code"]: s["root_folder_id"]
        for s in client.get("/api/v1/sections").json()["data"]["items"]
    }
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    check = post(client, f"/providers/{provider['id']}/test", expected_revision="1")
    assert check.status_code == 200
    drain(db)
    state = batch(client, preview(client, {"automation_enabled": True}))["feature_state"]
    assert state["automation"]
    client.headers["X-Feature-Version"] = state["version"]
    values = dict(
        name="数据库整理",
        source_folder_id=roots["inbox"],
        provider_id=provider["id"],
        mode=mode,
        keywords=["MySQL"],
        enabled=True,
        daily_limit=limit,
        **(
            {"target_folder_id": roots["work"], "tag_names": ["数据库"]}
            if mode == "organize"
            else {}
        ),
    )
    rule = post(client, "/ai/organization/rules", **values).json()["data"]
    return rule, values, roots


def release(db):
    with db.engine.begin() as conn:
        conn.execute(
            update(jobs)
            .where(jobs.c.type == "ai_auto_prepare", jobs.c.state == "pending")
            .values(run_after=now() - timedelta(seconds=1))
        )


def drain(db):
    for _ in range(20):
        if not run_once(db):
            return
    raise AssertionError("automatic processing did not converge")


def test_automatic_rule_debounces_and_user_move_is_protected(client, db):
    rule, values, roots = rule_setup(client, db, "organize")
    note = post(client, "/notes", title="MySQL 排查", markdown="正文保持").json()["data"]
    with db.engine.connect() as conn:
        job = conn.execute(select(jobs).where(jobs.c.type == "ai_auto_prepare")).mappings().one()
        assert (job["run_after"] - job["created_at"]).total_seconds() >= 14
    release(db)
    drain(db)
    actual = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert (
        actual["folder_id"] == roots["work"]
        and actual["tags"] == ["数据库"]
        and not actual["manual_folder"]
    )
    assert actual["markdown"] == "正文保持"
    op = client.get("/api/v1/ai/organization/operations").json()["data"]["items"][0]
    assert op["payload_json"]["automatic"]
    moved = client.patch(
        f"/api/v1/notes/{note['id']}/metadata",
        json=command(actual, expected_tree_revision=actual["tree_revision"],
                     target_folder_id=roots["inbox"]),
    )
    assert moved.status_code == 200 and moved.json()["data"]["manual_folder"]
    again = post(client, f"/ai/organization/rules/{rule['id']}/run").json()["data"]
    assert again["queued"] == 0


def test_pause_cancels_pending_work_and_daily_limit_is_per_rule(client, db):
    rule, values, roots = rule_setup(client, db, limit=1)
    post(client, "/notes", title="MySQL 一", markdown="资料")
    post(client, "/notes", title="MySQL 二", markdown="资料")
    release(db)
    drain(db)
    with db.engine.connect() as conn:
        sent = list(conn.execute(select(jobs).where(jobs.c.type == "ai_analysis")).mappings())
        assert len(sent) == 1
    post(client, "/notes", title="MySQL 三", markdown="资料")
    paused = post(
        client,
        "/ai/organization/rules",
        id=rule["id"],
        expected_revision="1",
        **{**values, "enabled": False},
    )
    assert paused.status_code == 200
    with db.engine.connect() as conn:
        assert conn.scalar(select(rules.c.enabled).where(rules.c.id == rule["id"])) is False
        assert not conn.scalar(
            select(jobs.c.id)
            .where(jobs.c.type == "ai_auto_prepare", jobs.c.state == "pending")
            .limit(1)
        )


def test_automatic_rules_cannot_classify_back_into_inbox(client, db):
    _, values, roots = rule_setup(client, db)
    response = post(
        client,
        "/ai/organization/rules",
        **{
            **values,
            "mode": "organize",
            "source_folder_id": roots["work"],
            "target_folder_id": roots["inbox"],
        },
    )
    assert response.status_code == 422
    assert len(client.get("/api/v1/ai/organization/rules").json()["data"]["items"]) == 1


def test_actions_are_source_checked_and_not_duplicated(client, db, monkeypatch):
    enable(client)
    note = post(client, "/notes", title="会议", markdown="需要核对日志，截止 2026-11-01。").json()[
        "data"
    ]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "核对日志",
            "keywords": [],
            "tag_suggestions": [],
            "folder_candidates": [],
            "action_items": [
                {
                    "title": "核对日志",
                    "quote": "需要核对日志，截止 2026-11-01。",
                    "due_date": "2026-11-01",
                }
            ],
        },
    )
    rid = send(
        client, "/ai/analyses", note_id=note["id"], source_revision="1", provider_id=provider["id"]
    )["request_id"]
    assert run_once(db)
    action = post(client, f"/ai/requests/{rid}/actions", kind="task", due_date="2026-11-01").json()[
        "data"
    ]
    repeat = post(client, f"/ai/requests/{rid}/actions", kind="task", due_date="2026-11-01").json()[
        "data"
    ]
    assert action["id"] == repeat["id"] and repeat["already_created"]
    another = send(
        client, "/ai/analyses", note_id=note["id"], source_revision="1", provider_id=provider["id"]
    )["request_id"]
    assert run_once(db)
    same_action = post(client, f"/ai/requests/{another}/actions", kind="task").json()["data"]
    assert same_action["id"] == action["id"] and same_action["already_created"]
    tasks = client.get("/api/v1/tasks").json()["data"]["items"]
    assert (
        len(tasks) == 1
        and tasks[0]["note_ids"] == [note["id"]]
        and tasks[0]["due_date"] == "2026-11-01"
    )
    saved = post(client, f"/ai/requests/{rid}/actions", kind="note", title="行动总结").json()[
        "data"
    ]
    body = client.get("/api/v1/notes/" + saved["id"]).json()["data"]["markdown"]
    assert "AI 整理" in body and f"note:{note['id']}" in body
    assert (
        client.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"]
        == "需要核对日志，截止 2026-11-01。"
    )


def test_sessions_remember_titles_and_history_is_scoped(client, db):
    enable(client)
    note = post(client, "/notes", title="MySQL", markdown="日志资料").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    scope = {"kind": "selected_notes", "note_ids": [note["id"]]}
    first = send(client, "/ai/questions", question="MySQL", provider_id=provider["id"], scope=scope)
    assert run_once(db)
    second = send(client, "/ai/questions", question="日志", provider_id=provider["id"], scope=scope)
    assert run_once(db)
    rows = client.get("/api/v1/ai/sessions").json()["data"]["items"]
    assert len(rows) == 2
    response = client.put(
        "/api/v1/ai/sessions/" + first["session_id"] + "/title",
        json={"operation_id": uid(), "library_epoch": client.epoch, "title": "数据库问答"},
    )
    assert response.status_code == 200
    assert (
        client.get("/api/v1/ai/sessions?q=数据库").json()["data"]["items"][0]["id"]
        == first["session_id"]
    )
    history = client.get("/api/v1/ai/history?session_id=" + second["session_id"]).json()["data"][
        "items"
    ]
    assert len(history) == 1 and history[0]["question"] == "日志"
    assert history[0]["created_at"].endswith("Z")


def test_excerpt_keeps_tail_windows_ties_and_the_first_zero_score():
    from app.modules.ai.retrieval import excerpt

    text = "a" * 480 + "X" * 30 + "z" * 30
    assert excerpt(text, ["xxx", "z"], 400) == text[250:] + "\n[…]\n" + text[500:]
    assert excerpt(text, ["xyz"], 400) == text[:400]
    assert excerpt(text, ["a"], 0) == ""
    assert excerpt(text, ["z"], 1) == "z"
    assert excerpt("abc" * 3000, [], 6000) == ("abc" * 3000)[:1400]


def test_lexical_retrieval_explains_synonyms_and_multiple_parts():
    from app.modules.ai.retrieval import terms, rank, excerpt

    text = (
        "开头"
        + "无关内容" * 1500
        + "\nTimeout from connection pool.\n"
        + "其他内容" * 1600
        + "\n数据库排查：必须检查日志，不是连接数问题。"
    )
    words = terms("数据库连接池超时怎么排查")
    assert rank({"title": "排查", "markdown": text}, words) > 0
    result = excerpt(text, words)
    assert (
        len(result) <= 6000
        and "Timeout from connection pool." in result
        and "不是连接数问题" in result
    )
    assert "[…]" in result


def test_action_dates_and_forged_quotes_are_rejected():
    import pytest
    from app.core.errors import Problem
    from app.modules.ai.actions import validate_items

    result = {
        "action_items": [{"title": "核对", "quote": "明天核对日志", "due_date": "2026-11-01"}]
    }
    validate_items(result, [{"excerpt": "明天核对日志"}])
    assert result["action_items"][0]["due_date"] is None
    with pytest.raises(Problem):
        validate_items(
            {"action_items": [{"title": "伪造", "quote": "不存在的依据"}]},
            [{"excerpt": "明天核对日志"}],
        )


def test_restore_pauses_automation_even_when_backed_up_enabled(client, db, tmp_path):
    from app.supervisor.backup import backup
    from restore_trial import restore_trial

    original, _, _ = rule_setup(client, db)
    with db.engine.connect() as conn:
        assert conn.scalar(select(rules.c.enabled).where(rules.c.id == original["id"])) is True
    path = tmp_path / "rules.zip"
    backup(db, path)
    with restore_trial(db, path, tmp_path) as restored:
        with restored.engine.connect() as conn:
            rule = conn.execute(select(rules)).mappings().one()
            assert not rule["enabled"] and rule["revision"] == 2
            assert rule["id"] == original["id"]


def test_unconfirmed_ai_writes_never_enqueue(client, db):
    note = post(client, "/notes", title="范围", markdown="只读").json()["data"]
    provider = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    calls = [
        ("/ai/analyses", dict(note_id=note["id"], source_revision=note["revision"])),
        ("/ai/organization/batches", dict(note_ids=[note["id"]])),
        ("/ai/questions", dict(question="问题", scope={"kind": "selected_notes",
                                                    "note_ids": [note["id"]]})),
    ]
    for status, code in [(403, "FEATURE_DISABLED"), (409, "UPGRADE_REQUIRED")]:
        if status == 409:
            enable(client)
        for route, fields in calls:
            denied = post(client, route, provider_id=provider["id"], **fields)
            assert denied.status_code == status and denied.json()["error"]["code"] == code
        with db.engine.connect() as conn:
            assert not conn.scalar(select(jobs.c.id).where(
                jobs.c.type.in_(["ai_question", "ai_analysis"])
            ))
