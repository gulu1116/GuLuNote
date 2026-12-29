from app.core.types import uid
from app.modules.writing.service import word_count
from test_notes import post


def test_visible_words():
    assert word_count("验证 API 2 次") == 4
    assert word_count("# 草稿 [文](https://site/) ![图](asset:1)\n\n~~~\nabc\n~~~") == 3
    assert word_count("中文 カタ 한글 123 hello") == 8


def state(client, nid):
    return client.get("/api/v1/writing/" + nid).json()["data"]


def original(client, nid):
    note = client.get("/api/v1/notes/" + nid).json()["data"]
    return dict(
        expected_revision=note["revision"],
        edit_token=note["edit_token"],
        library_id=note["library_id"],
        authorization_version=note["authorization_version"],
    )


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


def test_diary_marker_counts_for_goal_but_not_word_history(client, db):
    from test_time_reports import history, stats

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
