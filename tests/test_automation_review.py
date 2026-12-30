from app.modules.ai import service
from api_client import post
from ai_commands import application, rule_setup
from library_state import drain_automation as drain

RULES = "/ai/organization/rules"


def preview(client, id):
    result = client.get("/api/v1" + RULES, params={"preview": id})
    assert result.status_code == 200, result.text
    return result.json()["data"]


def test_rule_preview_skips_pending_pages_and_checks_body_only_matches(client, db):
    ids = [
        post(client, "/notes", title=str(i), markdown="长文\nmYsql" if i < 3 else "长文")
        .json()["data"]["id"] for i in range(23)
    ]
    rule, values, _ = rule_setup(client, db)
    assert [item["id"] for item in preview(client, rule["id"])["items"]] == ids[2::-1]
    other = post(client, RULES, **{**values, "name": "全部", "keywords": []}).json()["data"]
    page = preview(client, other["id"])
    assert [item["id"] for item in page["items"]] == ids[:2:-1]
    response = post(client, RULES + "/" + other["id"] + "/run", edit_token=page["edit_token"])
    assert response.json()["data"] == {"queued": 20}
    assert [item["id"] for item in preview(client, other["id"])["items"]] == ids[2::-1]


def test_rule_preview_is_local_and_bound_to_the_match_set(client, db, sql_calls):
    a = post(client, "/notes", title="MySQL 1").json()["data"]
    post(client, "/notes", title="other")
    b = post(client, "/notes", title="MySQL 2").json()["data"]
    rule, _, roots = rule_setup(client, db, "organize")
    id = rule["id"]
    endpoint = RULES + "/" + id + "/run"

    def check_snapshot():
        assert sum("FROM library_heads" in q for q in sql_calls) == 1
        # The feature snapshot already has the timezone. Approval also checks both paths.
        assert sum("FROM app_settings" in q for q in sql_calls) == 2
        assert sum("AS blocked" in q and "FROM folders" in q for q in sql_calls) == 1

    sql_calls.clear()
    first = preview(client, id)
    check_snapshot()
    assert {r["id"] for r in first["items"]} == {a["id"], b["id"]}
    assert post(client, endpoint).status_code == 409
    sql_calls.clear()
    result = post(client, endpoint, edit_token=first["edit_token"])
    check_snapshot()
    assert result.json()["data"]["queued"] == 2
    assert post(client, endpoint, edit_token=first["edit_token"]).status_code == 409
    drain(db)
    for note in (a, b):
        current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
        assert current["folder_id"] == roots["work"] and current["tags"] == ["数据库"]
    assert not preview(client, id)["items"]


def test_rule_retry_requires_fresh_review_and_enforces_quota(client, db, monkeypatch):
    post(client, "/notes", title="MySQL", markdown="长连接")
    rule, _, _ = rule_setup(client, db, limit=2)
    id = rule["id"]
    endpoint = RULES + "/" + id + "/run"
    first = preview(client, id)
    with monkeypatch.context() as stub:
        stub.setattr(service, "invoke", lambda *_: {"bad": True})
        assert post(client, endpoint, edit_token=first["edit_token"]).status_code == 200
        drain(db)
    retry = preview(client, id)
    assert retry["remaining"] == 1 and len(retry["items"]) == 1
    assert post(client, endpoint, edit_token=first["edit_token"]).status_code == 409
    assert post(client, endpoint, edit_token=retry["edit_token"]).status_code == 200
    drain(db)
    assert preview(client, id)["remaining"] == 0
    current = client.get("/api/v1/notes/" + first["items"][0]["id"] + "/ai-state").json()["data"]
    result = current["latest_success"]
    assert result["state"] == "completed"
    applied = post(
        client, f"/ai/analyses/{result['id']}/apply", tag_names=["模拟"], **application(result)
    )
    assert applied.status_code == 200, applied.text


def test_removed_service_can_still_be_paused(client, db):
    rule, values, _ = rule_setup(client, db)
    path = "/api/v1" + RULES
    assert client.get(path).json()["data"]["items"][0]["approved"]
    assert post(
        client, f"/providers/{values['provider_id']}/delete", expected_revision="1"
    ).is_success
    assert not client.get(path).json()["data"]["items"][0]["approved"]
    values.update(enabled=False, id=rule["id"], expected_revision=rule["revision"])
    result = post(client, RULES, **values)
    assert result.status_code == 200, result.text
    assert not client.get(path).json()["data"]["items"][0]["enabled"]


def test_listing_and_matching_batch_the_same_rule_approvals(client, db, sql_calls):
    from sqlalchemy import select
    from app.infrastructure.schema import jobs
    from app.core.types import now
    from trash_commands import recycle

    rule, values, roots = rule_setup(client, db, "organize")

    def add(**fields):
        return post(client, RULES, **{**values, **fields}).json()["data"]["id"]

    def review():
        sql_calls.clear()
        data = client.get("/api/v1" + RULES).json()["data"]
        valid = {r["id"] for r in data["items"] if r["approved"]}
        assert not any("parameters_json" in sql for sql in sql_calls)
        return valid, len(sql_calls)

    def create():
        before = now()
        sql_calls.clear()
        note = post(client, "/notes", title="sQL", markdown="MySQL 记录").json()["data"]["id"]
        assert not any("parameters_json" in sql for sql in sql_calls)
        cost, after = len(sql_calls), now()
        with db.engine.connect() as conn:
            rows = conn.execute(select(jobs.c.payload_json, jobs.c.run_after, jobs.c.state).where(
                jobs.c.type == "ai_auto_prepare", jobs.c.payload_json["note_id"].as_string() == note
            )).all()
        for _, due, state in rows:
            assert state == "pending" and (due - before).total_seconds() >= 15
            assert (due - after).total_seconds() <= 15
        assert len(rows) == len({p["rule_id"] for p, *_ in rows})
        return {p["rule_id"] for p, *_ in rows}, cost

    expected = {rule["id"]}
    valid, reads = review()
    queued, writes = create()
    assert valid == queued == expected
    folder = post(client, "/folders", parent_id=roots["work"], name="已删除").json()["data"]
    blocked = add(target_folder_id=folder["id"])
    recycle(client, "folder", folder["id"], folder["revision"]).raise_for_status()
    assert client.get("/api/v1" + RULES, params={"preview": blocked}).status_code == 409
    expected.update(add(name=str(i), target_folder_id=roots["life"]) for i in range(12))
    other = add(keywords=["不同关键词"])
    add(enabled=False)
    valid, many_reads = review()
    queued, many_writes = create()
    assert valid == expected | {other} and queued == expected
    assert many_reads == reads
    assert many_writes == writes


def test_late_rule_enqueue_failure_rolls_back_note_jobs_and_receipt(client, db):
    from sqlalchemy import event
    from app.core.errors import Problem
    from app.core.types import uid
    from library_state import snapshot

    _, values, _ = rule_setup(client, db)
    for i in range(50):
        post(client, RULES, **{**values, "name": str(i)}).raise_for_status()
    inserts = 0

    def stop(conn, cursor, query, *args):
        nonlocal inserts
        if query.startswith("INSERT INTO jobs "):
            inserts += 1
            if inserts == 2:
                raise Problem("INTERRUPTED", "simulate interruption")

    op = uid()

    def send():
        return post(client, "/notes", title="MySQL", operation_id=op)

    before = snapshot(db)
    engine = client.app.state.db.engine
    event.listen(engine, "after_cursor_execute", stop)
    try:
        assert send().status_code == 409 and inserts == 2
    finally:
        event.remove(engine, "after_cursor_execute", stop)
    assert snapshot(db) == before
    created = send().json()["data"]
    after = snapshot(db)
    assert len(after["jobs"]) == len(before["jobs"]) + 51
    assert send().json()["data"] == created and snapshot(db) == after


def test_rule_queue_and_worker_do_not_reload_feature_settings_under_one_lock(client, db):
    from collections import Counter
    from unittest.mock import patch
    from app.modules import features
    from app.worker.main import run_once

    post(client, "/notes", title="MySQL").raise_for_status()
    rule, _, _ = rule_setup(client, db, "organize")
    view = preview(client, rule["id"])
    path = RULES + "/" + rule["id"] + "/run"

    def reads(action):
        with patch.object(features, "read", wraps=features.read) as read:
            action()
        return list(Counter(call.args[0] for call in read.call_args_list).values())

    phases = [reads(lambda: post(client, path, edit_token=view["edit_token"]).raise_for_status())]
    phases.extend(reads(lambda: run_once(db)) for _ in range(3))
    phases.append(reads(lambda: post(client, "/notes", title="MySQL 新记录").raise_for_status()))
    # The analysis also writes progress under its own lock before the two dispatch checks.
    assert phases == [[1], [1, 1], [1] * 6, [1, 1], [1]]


def test_job_reuse_requires_the_same_rule_and_revision_in_the_same_lock(client, db):
    from app.infrastructure.uow import locked_library
    from app.core.types import uid
    from app.modules import features
    from app.modules.ai import rule_access

    first, values, _ = rule_setup(client, db)
    second = post(client, RULES, **{**values, "name": "另一条"}).json()["data"]

    def authorize(tx, rule_id, rights, revision=1):
        payload = dict(rule_id=rule_id, rule_revision=revision, feature_version=rights["version"])
        job = dict(type="ai_analysis", payload_json=payload)
        return features.job_access(tx, job, rights, with_rule=True)

    with locked_library(db) as tx:
        checked = authorize(tx, first["id"], features.permissions(tx))
        assert checked["job_rule"]["id"] == first["id"]
        assert authorize(tx, first["id"], checked, 2) is None
        assert authorize(tx, uid(), checked) is None
        other = authorize(tx, second["id"], checked)
        assert other["job_rule"]["id"] == second["id"]
        payload = dict(rule_id=second["id"], rule_revision=1)
        assert rule_access.validate_job(tx, payload, checked).rule["id"] == second["id"]

    post(client, RULES, **{**values, "id": first["id"], "enabled": False, "expected_revision": "1"}).raise_for_status()
    with locked_library(db) as tx:
        assert authorize(tx, first["id"], features.permissions(tx)) is None


def test_automatic_analysis_refreshes_rule_and_provider_once_at_each_boundary(client, db):
    from collections import Counter
    from sqlalchemy import event
    from app.worker.main import run_once

    note = post(client, "/notes", title="MySQL 审核").json()["data"]
    rule, _, roots = rule_setup(client, db, "organize")
    view = preview(client, rule["id"])
    ack = post(client, RULES + "/" + rule["id"] + "/run", edit_token=view["edit_token"])
    assert ack.json()["data"]["queued"] == 1
    assert run_once(db)
    rules, providers, features, checks = Counter(), Counter(), Counter(), Counter()

    def count(conn, cursor, sql, *args):
        if "WHERE provider_configs.library_id =" in sql:
            features[conn] += 1
        if "FROM ai_automation_rules" in sql:
            checks[conn] += 1
        if "ai_automation_rules.daily_limit" in sql:
            rules[conn] += 1
        if "WHERE provider_configs.id " in sql:
            providers[conn] += 1

    event.listen(db.engine, "before_cursor_execute", count)
    try:
        assert run_once(db)
    finally:
        event.remove(db.engine, "before_cursor_execute", count)
    # Claim, prepare, record intent, hand off and publish are separate decisions.
    assert list(rules.values()) == [1] * 5
    # Progress has its own transaction and only needs the ID. No second read of a checked rule.
    assert list(checks.values()) == [1] * 6
    assert providers == rules
    assert [features[conn] for conn in rules] == [1] * 5
    assert run_once(db)
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["folder_id"] == roots["work"]


def test_rule_move_only_preserves_body_and_labels_without_reading_tags(client, db, sql_calls):
    from api_client import command
    from app.worker.main import run_once

    note = post(client, "/notes", title="资料", markdown="正文匹配 mysql").json()["data"]
    path = "/api/v1/notes/" + note["id"]
    client.patch(path + "/metadata", json=command(note, new_tag_names=["手动"])).raise_for_status()
    _, values, roots = rule_setup(client, db, "organize")
    rule = post(client, RULES, **{**values, "name": "只移动", "tag_names": []}).json()["data"]
    view = preview(client, rule["id"])
    run = post(client, RULES + "/" + rule["id"] + "/run", edit_token=view["edit_token"])
    assert run.json()["data"]["queued"] == 1
    assert run_once(db) and run_once(db)
    sql_calls.clear()
    assert run_once(client.app.state.db)
    assert any("UPDATE notes " in q for q in sql_calls)
    tag_reads = [q for q in sql_calls if q.startswith("SELECT") and "note_tags." in q]
    after = client.get(path).json()["data"]
    assert after["folder_id"] == roots["work"]
    assert after["tags"] == ["手动"] and after["markdown"] == note["markdown"]
    assert not tag_reads


def test_an_authorized_move_in_progress_is_not_proposed_again(client, db):
    from app.worker.main import run_once

    note = post(client, "/notes", title="MySQL 文档").json()["data"]
    rule, _, roots = rule_setup(client, db, "organize")
    id = rule["id"]
    view = preview(client, id)
    ack = post(client, RULES + "/" + id + "/run", edit_token=view["edit_token"])
    assert ack.json()["data"]["queued"] == 1
    for step in ("prepare", "analysis", "apply"):
        assert not preview(client, id)["items"], step
        assert run_once(db)
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"]["folder_id"] == roots["work"]
