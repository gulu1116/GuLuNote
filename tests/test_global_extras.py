from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from app.core.types import uid
from app.infrastructure.uow import locked_tx
from app.modules.ai import global_context, global_extras as extras, knowledge_sources, retrieval, sources
from app.modules.ai.schema import citations
from api_client import get
from settings_commands import batch, preview
from ai_commands import enable, send as ask
from library_state import drain
from note_commands import submit_resource as submit
from project_commands import send
from time_commands import F, H, change, goal, post

TODAY = date(2026, 11, 24)


def local_evidence(tx, question, limit=8):
    with patch("app.modules.tasks.dates.now", return_value=datetime(2026, 11, 24, 4)):
        clock, _, _, rows = extras.read_context(tx, retrieval.norm(question), limit)
        assert clock.today == TODAY
        return rows


def lookup(db, question, limit=8):
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        results = local_evidence(tx, question, limit)
        valid = extras.validator(tx, results)
        assert len(results) <= limit and all(valid(e) for e in results)
        snapshots = knowledge_sources.snapshot(tx, results)
        assert all(r["status"] == "current" for r in knowledge_sources.inspect(tx, snapshots))
        return results


def invalid(db, item):
    with db.engine.begin() as conn:
        valid = extras.validator(locked_tx(db, conn), [item])
        assert not valid(item)


def test_relevant_sources_only_and_disabled_area(client, db):
    first = send(client, "create", owner_type="area", title="个人成长", next_step="阅读")
    send(client, "create", owner_type="area", title="家庭")
    post(
        client, "/api/v1/occasions", title="入职周年", target_date="2020-11-24", recurrence="yearly"
    )
    assert not lookup(db, "我的计划是什么")
    (area,) = lookup(db, "分析个人成长领域")
    assert area["source_id"] == first["id"] and "阅读" in area["excerpt"]
    (occasion,) = lookup(db, "今天有哪些纪念日")
    assert "2026-11-24" in occasion["excerpt"]
    assert not lookup(db, "明天有哪些纪念日")
    invalid(db, dict(occasion, content_hash="0" * 64))
    batch(client, preview(client, {"projects_enabled": False, "occasions_enabled": False}))
    assert not lookup(db, "汇总纪念日和领域")
    invalid(db, area)
    invalid(db, occasion)


def test_batch_checks_keep_individual_excerpts_periods_and_permission_changes(client, sql_calls):
    db = client.app.state.db
    for label in ("旅行", "培训", "工作"):
        send(client, "create", owner_type="area", title=label, next_step="复习")
        post(client, "/api/v1/occasions", title=label, target_date="2020-11-24", recurrence="yearly")
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        selected = local_evidence(tx, "今天的纪念日和领域")
        assert len(selected) == 6
        rows = knowledge_sources.snapshot(tx, selected)
        occasion = next(row for row in rows if row["kind"] == "occasion")
        stale = dict(occasion, metadata_json=dict(occasion["metadata_json"], end="2026-11-20"))
        changed = dict(occasion, title="与原件不同")
        padded = dict(occasion, id=occasion["id"] + " ")
        sql_calls.clear()
        result = knowledge_sources.inspect(tx, [stale, *rows, changed, padded, *rows])
        counts = [sum("FROM " + name + " " in q for q in sql_calls if q.startswith("SELECT"))
                  for name in ("areas", "occasions")]
    assert [r["status"] for r in result] == (
        ["missing"] + ["current"] * 6 + ["missing"] * 2 + ["current"] * 6
    )
    assert all(not r["excerpt"] for r in result if r["status"] == "missing")
    batch(client, preview(client, {"projects_enabled": False}))
    with db.engine.begin() as conn:
        after = knowledge_sources.inspect(locked_tx(db, conn), rows)
    assert all(r["status"] == ("missing" if r["kind"] == "area" else "current") for r in after)
    assert counts == [1, 1]


def test_weekly_fallback_keeps_explicit_extra_dates_and_reads_one_set_of_flags(client, clock, sql_calls):
    clock("2026-11-24T12:00")
    post(client, H, action="create", title="散步")
    db = client.app.state.db
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        query = sources.eligible(tx, {"kind": "all", "include_global": True})
        for period, week, start, end in [
            ("", "2026-11-23", "2026-11-18", "2026-11-25"),
            ("本 周", "2026-11-23", "2026-11-23", "2026-11-30"),
            ("今天", "2026-11-24", "2026-11-24", "2026-11-25"),
        ]:
            text = period + "的 习 惯、剪藏、专注和领域"
            cmd = SimpleNamespace(question=text, workflow="weekly")
            sql_calls.clear()
            _, _, rows, context, _ = global_context.collect(tx, cmd, query, retrieval.terms(text))
            assert context["range_start"] == week
            [meta] = [e["metadata_json"] for e in rows if e["source_kind"] == "habit"]
            assert (meta["start"], meta["end"]) == (start, end)
            assert sum("FROM app_settings" in sql for sql in sql_calls) == 1


def test_nearest_keeps_database_ties_and_excludes_unnamed_dates_before_ranking(client, monkeypatch):
    from datetime import timedelta
    from app.modules.occasions.schema import occasions

    db = client.app.state.db
    ids = sorted(uid() for _ in range(80))
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        data = dict(library_id=tx.lid, revision=1, mode="until", recurrence="once",
                    target_date=TODAY, updated_at=datetime(2026, 11, 24), pinned=False,
                    state="active", bindings={})
        conn.execute(occasions.insert(), [
            dict(data, id=id, title="同日" + str(i)) for i, id in enumerate(ids[:-2])
        ] + [
            dict(data, id=ids[-2], title="闰日", target_date=date(2016, 2, 29), recurrence="leap_only"),
            dict(data, id=ids[-1], title="远 行", target_date=TODAY + timedelta(days=90)),
        ])
        built = []
        original = extras._item

        def observe(kind, row, *args, **kwargs):
            built.append(row["id"])
            return original(kind, row, *args, **kwargs)

        monkeypatch.setattr(extras, "_item", observe)
        rows = local_evidence(tx, "纪念日")
        assert [item["source_id"] for item in rows] == ids[:8]
        count = len(built)
        assert not local_evidence(tx, "今天的远行纪念日")
        [trip] = local_evidence(tx, "远行纪念日")
        assert trip["source_id"] == ids[-1]
        [leap] = local_evidence(tx, "闰日纪念日")
        assert "本次日期：2028-02-29" in leap["excerpt"]
        assert count == 8


def test_named_occasion_does_not_depend_on_an_unreadable_unrelated_record(client):
    import pytest
    from app.modules.occasions.schema import occasions

    db = client.app.state.db
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        row = dict(library_id=tx.lid, revision=1, mode="until", target_date=TODAY,
                   updated_at=datetime(2026, 11, 24), pinned=False, state="active", bindings={})
        first, last = sorted([uid(), uid()])
        conn.execute(occasions.insert(), [
            dict(row, id=first, title="无关", recurrence="unknown"),
            dict(row, id=last, title="重 逢", recurrence="once"),
        ])
        [selected] = local_evidence(tx, "重逢纪念日")
        assert selected["source_id"] == last
        with pytest.raises(KeyError):
            local_evidence(tx, "纪念日")


def test_extra_reads_bind_each_question_library_range_and_id_list(client, db):
    from app.modules.resources.schema import clips

    old, new = [
        submit(client, "clips", title=title, excerpt=title)["id"] for title in ("春分", "冬至")
    ]
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        conn.execute(clips.update().where(clips.c.id == old).values(
            created_at=datetime(2026, 11, 23, 17), status="read",
        ))
        conn.execute(clips.update().where(clips.c.id == new).values(created_at=datetime(2026, 11, 24, 2)))

        def read(question="", limit=1, ids=None, zone="Asia/Shanghai", ctx=tx):
            rows = extras._matching(
                ctx, "clip", question, limit, TODAY, TODAY, date(2026, 11, 25), ids, zone=zone,
            )
            return [e["source_id"] for e in rows]

        assert read() == [new]
        assert read("春分") == [old]
        assert read("春分", zone="UTC") == [new]
        assert read("未读", 2) == [new]
        assert read(limit=2) == [new, old]
        assert read(ids=[new]) == [new]
        assert read(ids=[old, new]) == sorted([old, new])
        assert not read(ids=[old], ctx=SimpleNamespace(conn=conn, lid=uid()))
        conn.execute(clips.update().where(clips.c.id == old).values(archived=True))
        assert not read(ids=[old])
        assert read("春分") == [new]


def test_clippings_and_text_only_outcomes(client, db):
    note = post(client, "/api/v1/notes", title="独立笔记", markdown="内部原文")
    task = post(client, "/api/v1/tasks", title="交付")
    submit(client, "clips", note_id=note["id"])
    clip = submit(
        client,
        "clips",
        title="产品设计",
        excerpt="引导",
        annotation="批注",
        url="https://example.test/token",
    )
    options = dict(task_id=task["id"], delivered="2026-11-24")
    submit(
        client,
        "outcomes",
        title="副本",
        kind="fixed",
        note_id=note["id"],
        note_revision="1",
        **options,
    )
    submit(client, "outcomes", title="文案", kind="text", content="已校对", **options)
    article, outcome = lookup(db, "列出我的剪藏和成果")
    assert article["source_id"] == clip["id"] and "引导" in article["excerpt"]
    assert "已校对" in outcome["excerpt"] and outcome["source_kind"] == "outcome"
    assert all(
        word not in str((article, outcome)) for word in ("批注", "token", "内部原文", "独立笔记")
    )
    submit(client, "clips/" + clip["id"], action="archive", expected_revision="1")
    invalid(db, article)
    assert not lookup(db, "我的剪藏")
    submit(client, "clips", url="https://example.test/private-path?access=secrets")
    (plain,) = lookup(db, "未读文章")
    assert plain["title"] == "example.test" and "private-path" not in str(plain)
    assert not lookup(db, "2021-02-10 的剪藏")


def test_habit_evidence_retains_original_cutoff_and_only_last_31_dates(client, db, clock):
    from datetime import timedelta

    from app.modules.routines.schema import habit_checks

    clock("2026-11-24T08:00")
    first = date(2026, 10, 1)
    goal_id = post(client, H, action="create", title="晨读", start_day=str(first))["id"]
    post(client, H, action="create", title="次日开始", start_day="2026-11-02")
    with db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        conn.execute(habit_checks.insert(), [
            dict(library_id=tx.lid, habit_id=goal_id, day=first + timedelta(days=i), remark="不发送")
            for i in range(33)
        ])
        # Rechecking a saved period can see later checks than its original 'today'.
        today = date(2026, 10, 20)
        args = (tx, "habit", "打卡", 8, today, first)
        item, = extras._matching(*args, date(2026, 11, 2))
        assert "计划 32 天，截至 2026-10-20 应打卡 20 天，已打卡 32 天。" in item["excerpt"]
        dates = item["excerpt"].split("最近打卡日期：")[1].split("、")
        assert dates == [str(first + timedelta(days=i)) for i in range(1, 32)]
        assert item["metadata_json"]["partial"] and "不发送" not in str(item)
        shorter, = extras._matching(*args, date(2026, 11, 1))
        assert not shorter["metadata_json"]["partial"]
        verify = extras.validator(tx, [item, shorter])
        assert verify(item) and verify(shorter)
        assert not verify(dict(item, excerpt=shorter["excerpt"]))


def test_focus_and_habits_recent_review_and_purge(client, db, clock):  # noqa: F811
    clock("2026-11-23T23:50")
    key = post(client, F, action="start")["id"]
    clock("2026-11-24T00:15")
    post(client, F, action="finish", id=key)
    post(client, H, action="create", title="散步")
    change(client, "check", day=str(TODAY), done=True, remark="不发送打卡备注")
    recent = lookup(db, "分析最近状态")
    assert {e["source_kind"] for e in recent} == {"focus", "habit"}
    assert "不发送" not in str(recent)
    habit, session = lookup(db, "今天的打卡和专注")
    assert "已打卡 1 天" in habit["excerpt"]
    assert "15 分 0 秒" in session["excerpt"]
    invalid(db, dict(session, source_id=uid()))
    enable(client)
    provider = post(client, "/api/v1/providers", display_name="模拟", kind="mock")
    question = ask(
        client,
        "/ai/questions",
        provider_id=provider["id"],
        scope={"kind": "all", "include_global": True},
        question="今天打卡了吗",
    )
    drain(db)
    path = "/api/v1/ai/requests/" + question["request_id"]
    result = get(client, path)
    assert result["state"] == "completed" and result["evidence"][0]["title"] == "散步"
    change(client, "check", day=str(TODAY), done=False)
    invalid(db, habit)
    assert not get(client, path)["evidence"][0]["excerpt"]
    change(client, "archive")
    assert not lookup(db, "今天打卡")
    change(client, "purge", preview=goal(client)["impact"]["preview"])
    assert not get(client, H)["targets"]
    assert get(client, path)["state"] == "sources_deleted"
    with db.engine.connect() as conn:
        old = conn.execute(select(citations)).mappings().one()
        assert old["state"] == "deleted" and not old["title"] and not old["excerpt"]
