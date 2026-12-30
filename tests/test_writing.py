import pytest

from app.core.types import uid
from app.modules.writing.progress import word_count
from api_client import post
from capture_commands import scope, upload_image
from note_commands import original
from time_commands import history, stats


def test_visible_words():
    assert word_count("验证 API 2 次") == 4
    assert word_count("# 草稿 [文](https://site/) ![图](asset:1)\n\n~~~\nabc\n~~~") == 3
    assert word_count("中文 カタ 한글 123 hello") == 8


def test_word_count_distinguishes_plain_lines_from_markdown_blocks():
    from unittest.mock import patch
    from app.modules.notes.document_parser import parser

    with patch.object(parser, "parse", wraps=parser.parse) as parsed:
        assert word_count("漢字かな한글𠮷\U000323af abc 1 23") == 10
        assert word_count("x  https://site/abc123 世界") == 3
        assert word_count("Café 42!") == 1
        assert word_count("👩‍💻📆🐈") == 0
        parsed.assert_not_called()
    assert word_count("    四个空格缩进的代码块") == 0
    assert word_count("~~~中文") == 0
    assert word_count("1. 任务 API 2") == 3
    assert word_count(" ![标](asset:123) [原](test)") == 1
    assert word_count("参考&#20013;文") == 4
    assert word_count("正文 <https://a.test/甲> 外部") == 4
    assert word_count("a\r\n    b\x00中") == 3


def state(client, nid):
    return client.get("/api/v1/writing/" + nid).json()["data"]


def test_move_replay_restores_one_draft_and_one_copy(client):
    n = post(client, "/notes", markdown="🌱原文选段").json()["data"]["id"]
    other = post(client, "/notes", markdown="原文").json()["data"]["id"]
    path = "/writing/" + n
    cmd = dict(**original(client, n), operation_id=uid(), action="cut", body="选段", offset=3)
    for _ in range(2):
        r = post(client, path, **cmd)
        assert r.status_code == 200, r.text
    assert client.get("/api/v1/notes/" + n).json()["data"]["markdown"] == "🌱原文"
    (draft,) = state(client, n)["drafts"]
    assert not state(client, other)["drafts"]
    args = dict(draft_id=draft["id"], draft_revision=draft["revision"], offset=3)
    assert (
        post(
            client, "/writing/" + other, **original(client, other), **args, action="insert"
        ).status_code
        == 409
    )
    assert post(client, path, **original(client, n), **args, action="replace").status_code == 409
    move = dict(**original(client, n), operation_id=uid(), action="insert", **args)
    for _ in range(2):
        response = post(client, path, **move)
        assert response.status_code == 200, response.text
    assert not state(client, n)["drafts"]
    assert client.get("/api/v1/notes/" + n).json()["data"]["markdown"] == "🌱原文选段"


def test_draft_shapes_ranges_and_conflicts_preserve_the_original(client):
    from datetime import datetime

    prefix = "🌿甲\r\n重复片段\r\n"
    part = "重复片段"
    body = prefix + part + "\n尾段"
    nid = post(client, "/notes", markdown=body).json()["data"]["id"]
    path = "/writing/" + nid
    proof = original(client, nid)
    assert post(client, path, **proof, action="goal", target=1000, deadline="2028-02-29").is_success
    assert post(client, path, **proof, action="copy", offset=len(prefix), body=part).is_success
    saved = state(client, nid)
    goal, (draft,) = saved["goal"], saved["drafts"]
    assert (draft["body"], draft["original"], draft["offset"]) == (part, part, len(prefix))
    assert draft["revision"] == "1" and draft["created_at"].endswith("Z")
    assert goal["achieved"] is None and goal["deadline"] == "2028-02-29"
    assert datetime.fromisoformat(goal["created_at"]).tzinfo is None
    edit = dict(draft_id=draft["id"], draft_revision=draft["revision"])
    for extra, code in [
        (dict(action="cut", offset=3, body=part), "SOURCE_CHANGED"),
        (dict(action="insert", offset=len(body)+1, **edit), "SOURCE_CHANGED"),
        (dict(action="replace", offset=0, **edit), "SOURCE_CHANGED"),
        (dict(action="edit", draft_id=draft["id"], draft_revision="10"), "REVISION_CONFLICT"),
        (dict(action="edit", body=" ", **edit), "INVALID_INPUT"),
    ]:
        r = post(client, path, **proof, **extra)
        assert r.status_code >= 400 and r.json()["error"]["code"] == code
        assert state(client, nid) == saved
    cmd = dict(**proof, **edit, operation_id=uid(), action="edit", body="已换")
    response = post(client, path, **cmd)
    assert response.is_success and post(client, path, **cmd).json()["data"] == response.json()["data"]
    (changed,) = state(client, nid)["drafts"]
    assert changed == dict(draft, body="已换", revision="2")
    edit.update(draft_revision="2")
    assert post(client, path, **proof, **edit, action="replace", offset=len(prefix)).is_success
    assert state(client, nid)["drafts"] == []
    assert client.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == prefix + "已换\n尾段"


def test_draft_metadata_only_requests_skip_body_reads(client, sql_calls):
    nid = post(client, "/notes", markdown="长正文" * 8192).json()["data"]["id"]
    path = "/writing/" + nid
    proof = original(client, nid)
    sql_calls.clear()
    assert post(client, path, **proof, action="add", body="初稿").is_success
    draft, = state(client, nid)["drafts"]
    assert not any("notes.markdown" in q for q in sql_calls)
    for action, revision in (("edit", "1"), ("delete", "2")):
        sql_calls.clear()
        response = post(client, path, **proof, action=action, draft_id=draft["id"],
                        draft_revision=revision, body="再版")
        assert response.is_success
        for query in sql_calls:
            if query.startswith("SELECT"):
                assert "notes.markdown" not in query
                assert "writing_drafts.body" not in query and "writing_drafts.original" not in query
    assert not state(client, nid)["drafts"]
    assert client.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == "长正文" * 8192


@pytest.mark.parametrize("writing, activity, words", [
    (False, False, False), (False, False, True), (True, True, False), (True, True, True),
])
def test_writing_goal_is_independent_of_each_recording_switch(client, db, sql_calls, writing, activity, words):
    from sqlalchemy import select
    from app.infrastructure.schema import events
    from app.infrastructure.uow import locked_tx
    from app.modules.features import store
    from app.modules.writing.schema import goals
    from note_commands import edit

    note = post(client, "/notes", markdown="甲").json()["data"]
    nid = note["id"]
    goal = post(client, "/writing/" + nid, **original(client, nid), action="goal", target=2)
    assert goal.status_code == 200
    with db.engine.begin() as conn:
        store(locked_tx(db, conn), {
            "writing_enabled": writing,
            "word_history_enabled": words,
            "activity_history_enabled": activity,
        })
    sql_calls.clear()
    edit(client, note, "甲乙")
    assert sum("FROM writing_goals" in sql for sql in sql_calls) == int(writing)
    expected = {}
    if words:
        expected["net"] = 1
    if activity:
        expected["active"] = True
    with db.engine.connect() as conn:
        assert bool(conn.scalar(select(goals.c.achieved).where(goals.c.note_id == nid))) == writing
        logged = conn.scalars(select(events.c.delta).where(
            events.c.entity_type == "writing", events.c.entity_id == nid
        )).all()
        assert logged == ([expected] if expected else [])


def test_document_goal_and_stale_inputs(client):
    n = post(client, "/notes", markdown="文" * 1247).json()["data"]["id"]
    path = "/writing/" + n
    proof = original(client, n)
    assert post(client, path, **proof, action="add", body="字" * 900).status_code == 200
    assert post(client, path, **proof, action="goal", target=2000).status_code == 200
    goal = state(client, n)["goal"]
    assert not goal["achieved"] and goal["target"] == 2000
    assert post(client, path, **proof, action="goal", target=1).status_code == 409
    assert (
        post(client, path, **proof, action="goal", goal_id=goal["id"], target=1200).status_code
        == 200
    )
    assert state(client, n)["goal"]["achieved"]
    assert post(client, path, **proof, action="cut", offset=1, body="不同").status_code == 409
    assert len(state(client, n)["drafts"]) == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_draft_cut_keeps_encoded_asset_and_respects_word_history(client, db, enabled):
    from unittest.mock import call, patch
    from app.modules.notes.document_parser import parser
    from app.modules.writing import progress

    from sqlalchemy import select
    from app.modules.assets.schema import refs

    row = post(client, "/notes", title="附件").json()["data"]
    nid = row["id"]
    note = "/api/v1/notes/" + nid
    path = "/writing/" + nid
    _, upload = upload_image(client, scope(client), None, "blue", note_id=nid)
    aid = upload["asset_id"]
    row = client.get(note).json()["data"]
    first = f"![图](a&#x73;set&#58;{aid})\n\n- [ ] 待办\n\n"
    body = first + "选段"
    save = dict(operation_id=uid(), library_id=row["library_id"], library_epoch=client.epoch,
                writer_id=uid(), client_seq="1", base_revision=row["revision"],
                base_content_hash=row["content_hash"], edit_token=row["edit_token"],
                save_kind="manual", title=row["title"], markdown=body)
    assert client.put(note + "/content", json=save).is_success
    history(db, enabled)
    current = client.get(note).json()["data"]
    proof = original(client, nid)
    blocked = post(client, path, **proof, action="cut", body="73;", offset=body.index("73;"))
    assert blocked.status_code == 422 and blocked.json()["error"]["code"] == "INVALID_INPUT"
    assert client.get(note).json()["data"] == current
    assert state(client, nid)["drafts"] == []
    cmd = dict(**proof, action="cut", body="选段", offset=len(first), operation_id=uid())
    with patch.object(parser, "parse", wraps=parser.parse) as parsed, patch.object(
        progress, "count_parts", wraps=progress.count_parts
    ) as counted:
        cut = post(client, path, **cmd)
        assert cut.is_success
        replay = post(client, path, **cmd)
        assert parsed.call_args_list == [call(body), call(first)]
        assert counted.call_count == int(enabled)
    assert replay.headers["x-operation-replayed"] == "true"
    assert replay.json()["data"] == cut.json()["data"]
    assert client.get(note).json()["data"]["markdown"] == first
    draft, = state(client, nid)["drafts"]
    assert draft["body"] == "选段"
    if enabled:
        assert sum(stats(client)["words"].values()) == -2
    with db.engine.connect() as conn:
        kinds = list(conn.scalars(select(refs.c.ref_kind).where(refs.c.asset_id == aid)))
        assert kinds.count("current") == 1 and kinds.count("version") == 2

    # An unchanged replacement consumes its draft and still advances the revision.
    previous = client.get(note).json()["data"]
    assert post(client, path, **original(client, nid), action="copy", body="待办",
                offset=first.index("待办")).is_success
    copied = next(d for d in state(client, nid)["drafts"] if d["body"] == "待办")
    proof = original(client, nid)
    with patch.object(parser, "parse", wraps=parser.parse) as parsed:
        assert post(client, path, **proof, action="replace", offset=copied["offset"],
                    draft_id=copied["id"], draft_revision=copied["revision"]).is_success
        parsed.assert_not_called()
    current = client.get(note).json()["data"]
    assert current["markdown"] == first
    assert int(current["revision"]) == int(previous["revision"]) + 1
    assert state(client, nid)["drafts"] == [draft]


def test_diary_marker_counts_for_goal_but_not_word_history(client, db):
    history(db, True)
    nid = post(client, "/notes", markdown="甲").json()["data"]["id"]
    path = "/writing/" + nid
    proof = original(client, nid)
    assert post(client, path, **proof, action="goal", target=3).is_success
    assert not state(client, nid)["goal"]["achieved"]
    body = "## [快速捕捉](#day-cafe)\n\n乙\n"
    assert post(client, path, **proof, action="add", body=body).is_success
    draft, = state(client, nid)["drafts"]
    move = dict(
        **proof, operation_id=uid(), action="insert", draft_id=draft["id"],
        draft_revision=draft["revision"],
    )
    for _ in range(2):
        assert post(client, path, **move).is_success
    assert state(client, nid)["goal"]["achieved"]
    assert sum(stats(client)["words"].values()) == 1
    assert client.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == body + "甲"
