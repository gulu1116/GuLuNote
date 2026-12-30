import pytest
from sqlalchemy import select
from app.core.types import uid
from app.modules.ai import service
from app.modules.catalog.schema import folders
from app.worker.main import run_once
from api_client import post
from ai_commands import application, confirmed_post, enable


def analysis(client, db, monkeypatch):
    enable(client)
    roots = {
        r["code"]: r["root_folder_id"]
        for r in client.get("/api/v1/sections").json()["data"]["items"]
    }
    n = post(
        client, "/notes", title="连接池", markdown="学习数据库连接池，不能直接扩大连接数。"
    ).json()["data"]
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    monkeypatch.setattr(
        service,
        "invoke",
        lambda *args: {
            "summary": "模拟摘要",
            "keywords": ["数据库"],
            "folder_candidates": [
                {"folder_id": roots["study"], "reason": "根目录不能作为模型的具体推荐"}
            ],
            "new_folder_proposals": [
                {
                    "parent_id": roots["study"],
                    "segments": ["数据库", "连接池"],
                    "reason": "学习资料",
                }
            ],
            "tag_suggestions": [],
        },
    )
    rid = confirmed_post(
        client, "/ai/analyses", note_id=n["id"], source_revision="1", provider_id=p["id"]
    ).json()["data"]["request_id"]
    assert run_once(db)
    result = client.get("/api/v1/ai/requests/" + rid).json()["data"]
    assert result["state"] == "completed"
    return roots, n, result


def test_confirm_classification_creates_path_once_and_is_reversible(client, db, monkeypatch):
    roots, n, r = analysis(client, db, monkeypatch)
    assert not r["result_json"]["folder_candidates"]
    assert all(f["path"][0] != "待整理" for f in r["result_json"]["folder_context"])
    payload = application(r)
    denied = post(client, f"/ai/analyses/{r['id']}/apply", folder_id=roots["inbox"], **payload)
    assert denied.status_code == 422
    applied = post(
        client,
        f"/ai/analyses/{r['id']}/apply",
        new_folder_proposal=r["result_json"]["new_folder_proposals"][0],
        **payload,
    ).json()["data"]
    current = client.get("/api/v1/notes/" + n["id"]).json()["data"]
    assert current["folder_id"] != roots["inbox"] and not current["archived_at"]
    assert current["markdown"] == "学习数据库连接池，不能直接扩大连接数。"
    post(client, f"/ai/organization/operations/{applied['operation_id']}/undo")
    assert client.get("/api/v1/notes/" + n["id"]).json()["data"]["folder_id"] == roots["inbox"]


def test_manual_classification_reuses_normalized_prefix_and_undo_keeps_existing_folder(
    client, db, monkeypatch
):
    root = next(s["root_folder_id"] for s in client.get("/api/v1/sections").json()["data"]["items"]
                if s["code"] == "work")
    existing = post(client, "/folders", parent_id=root, name="Café").json()["data"]["id"]
    roots, note, result = analysis(client, db, monkeypatch)
    endpoint = f"/ai/analyses/{result['id']}/apply"

    def apply(segments):
        return post(client, endpoint, manual_selection=True, target_path=["工作"],
                    new_folder_proposal={"parent_id": root, "segments": segments}, **application(result))

    assert apply(["临时", " "]).status_code == 422
    response = apply(["  CAFE\u0301  ", "工作流", "记录"])
    assert response.is_success
    path = "/api/v1/notes/" + note["id"]
    target = client.get(path).json()["data"]["folder_id"]
    parts = client.get(f"/api/v1/folders/{target}/path").json()["data"]["items"]
    assert [p["name"] for p in parts] == ["工作", "Café", "工作流", "记录"]
    assert parts[1]["id"] == existing
    operation = response.json()["data"]["operation_id"]
    assert post(client, f"/ai/organization/operations/{operation}/undo").is_success
    assert client.get(path).json()["data"]["folder_id"] == roots["inbox"]
    with db.engine.connect() as conn:
        assert conn.scalars(select(folders.c.id).where(folders.c.is_root.is_(False))).all() == [existing]


@pytest.mark.parametrize("change", ["note", "subfolder", "rename"])
def test_undo_removes_only_empty_suffix_below_later_edits(client, db, monkeypatch, change):
    roots, note, result = analysis(client, db, monkeypatch)
    applied = post(client, f"/ai/analyses/{result['id']}/apply", manual_selection=True,
                   target_path=["工作"], **application(result),
                   new_folder_proposal=dict(parent_id=roots["work"], segments=["组", "主题", "空层"]))
    operation = applied.json()["data"]["operation_id"]
    with db.engine.connect() as conn:
        ids = dict(conn.execute(select(folders.c.name, folders.c.id)).all())
    middle = ids["主题"]
    if change == "note":
        new = post(client, "/notes", folder_id=middle, markdown="后写的记录").json()["data"]["id"]
    elif change == "subfolder":
        child = post(client, "/folders", parent_id=middle, name="自建").json()["data"]["id"]
    else:
        assert client.put(f"/api/v1/folders/{middle}/name", json=dict(
            operation_id=uid(), library_epoch=client.epoch, expected_revision="1", name="改名"
        )).is_success
    for _ in range(2):
        assert post(client, f"/ai/organization/operations/{operation}/undo").is_success
    assert client.get(f"/api/v1/notes/{note['id']}").json()["data"]["folder_id"] == roots["inbox"]
    assert client.get(f"/api/v1/folders/{ids['空层']}/path").status_code == 404
    parts = client.get(f"/api/v1/folders/{middle}/path").json()["data"]["items"]
    assert [f["name"] for f in parts] == ["工作", "组", "改名" if change == "rename" else "主题"]
    if change == "note":
        current = client.get(f"/api/v1/notes/{new}").json()["data"]
        assert current["folder_id"] == middle and current["markdown"] == "后写的记录"
    if change == "subfolder":
        assert client.get(f"/api/v1/folders/{child}/path").is_success


def test_invalid_organization_target_is_isolated_and_preserves_the_original_grant(client, db, monkeypatch):
    roots, note, result = analysis(client, db, monkeypatch)
    rid = result["id"]
    proof = application(result)
    url = f"/ai/analyses/{rid}/apply"
    for manual in (True, False):
        for target in ({"folder_id": "错误目录"}, {"new_folder_proposal": {"parent_id": "错误目录", "segments": ["子"]}}):
            denied = post(client, url, manual_selection=manual, target_path=["错误"], **target, **proof)
            assert denied.status_code == 404 and denied.json()["error"]["code"] == "NOT_FOUND"
    for parent in ({"id": roots["work"]}, [roots["work"]], False, 0):
        denied = post(client, url, manual_selection=True, target_path=["工作"],
                      new_folder_proposal={"parent_id": parent, "segments": ["子"]}, **proof)
        assert denied.status_code == 422 and denied.json()["error"]["code"] == "INVALID_INPUT"
    item = dict(**proof, operation_id=uid(), library_epoch=client.epoch, folder_id="未知")
    group = post(client, "/ai/organization/apply", items={rid: item})
    assert group.json()["data"]["items"] == {rid: {"error": "NOT_FOUND"}}
    current = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert current["revision"] == note["revision"] and current["folder_id"] == note["folder_id"]
    assert post(client, url, folder_id=roots["study"], **proof).is_success


def test_manual_path_requires_current_snapshot_and_max_three_new_levels(client, db, monkeypatch):
    roots, n, r = analysis(client, db, monkeypatch)
    payload = application(r)
    endpoint = f"/ai/analyses/{r['id']}/apply"
    assert (
        post(
            client,
            endpoint,
            manual_selection=True,
            target_path=["错误"],
            folder_id=roots["work"],
            **payload,
        ).status_code
        == 409
    )
    assert (
        post(
            client,
            endpoint,
            manual_selection=True,
            target_path=["工作"],
            new_folder_proposal={"parent_id": roots["work"], "segments": ["a", "b", "c", "d"]},
            **payload,
        ).status_code
        == 422
    )
    assert (
        post(
            client,
            endpoint,
            manual_selection=True,
            target_path=["工作"],
            new_folder_proposal={"parent_id": roots["work"], "segments": ["排查"]},
            **payload,
        ).status_code
        == 200
    )
    with db.engine.connect() as c:
        assert not list(c.execute(select(folders).where(folders.c.name == "a")))


@pytest.mark.parametrize("current", [True, False])
def test_draft_neither_reads_nor_overwrites_another_library(client, db, monkeypatch, current):
    from app.modules.ai.schema import organization_drafts as drafts

    _, _, request = analysis(client, db, monkeypatch)
    rid = request["id"]
    path = f"/api/v1/ai/analyses/{rid}/selection"
    original = dict(id=rid, library_id=uid(), epoch=client.epoch if current else uid(),
                    selection_json={"tags": ["另一资料库"]}, revision=3)
    with db.engine.begin() as conn:
        conn.execute(drafts.insert().values(**original))
    read = client.get(path)
    write = client.put(path, json=dict(operation_id=uid(), library_epoch=client.epoch,
                                      expected_revision="3" if current else "0", selection={}))
    with db.engine.connect() as conn:
        after = conn.execute(select(drafts).where(drafts.c.id == rid)).mappings().one()
    assert after == original
    for response in (read, write):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


def test_drafts_survive_reload_and_reject_concurrent_overwrite(client, db, monkeypatch):
    roots, n, r = analysis(client, db, monkeypatch)
    endpoint = f"/ai/analyses/{r['id']}/selection"
    selection = {"folder": "new:0", "tags": ["数据库"]}
    assert (
        client.put(
            "/api/v1" + endpoint,
            json={
                "operation_id": uid(),
                "library_epoch": client.epoch,
                "expected_revision": "0",
                "selection": selection,
            },
        ).status_code
        == 200
    )
    data = client.get("/api/v1" + endpoint).json()["data"]
    assert data["revision"] == "1" and data["selection"] == selection
    response = client.put(
        "/api/v1" + endpoint,
        json={
            "operation_id": uid(),
            "library_epoch": client.epoch,
            "expected_revision": "0",
            "selection": {"folder": "", "tags": []},
        },
    )
    assert response.status_code == 409
    assert client.get("/api/v1" + endpoint).json()["data"]["selection"] == selection


def test_selection_checks_owner_then_shape_then_revision_and_reuses_stale_key(
    client, db, monkeypatch, sql_calls,
):
    from app.modules.ai.schema import organization_drafts as drafts

    _, _, request = analysis(client, db, monkeypatch)
    rid = request["id"]
    path = f"/api/v1/ai/analyses/{rid}/selection"

    def save(selection, version="0", url=path):
        body = dict(operation_id=uid(), library_epoch=client.epoch,
                    expected_revision=version, selection=selection)
        return client.put(url, json=body)

    assert save({"tags": None}, "7", path.replace(rid, uid())).status_code == 404
    for bad in ({"x": 0}, {"tags": ""}, {"folder": True}, {"folder": "a" * 4097},
                {"tags": [0]}, {"tags": ["a"] * 31}, {"tags": ["a" * 129]}):
        assert save(bad, "7").status_code == 422
    selection = {"folder": "a" * 4096, "tags": ["签" * 128] * 30}
    assert save(selection).json()["data"] == {"revision": "1"}
    with db.engine.begin() as conn:
        conn.execute(drafts.update().where(drafts.c.id == rid).values(epoch=uid(), revision=7))
    sql_calls.clear()
    assert client.get(path).json()["data"] == {"selection": None, "revision": "0"}
    assert save({}, "7").status_code == 409
    assert save({}).json()["data"] == {"revision": "1"}
    assert client.get(path).json()["data"] == {"selection": {}, "revision": "1"}
    reads = [q for q in sql_calls if q.startswith("SELECT") and "ai_organization_drafts" in q]
    assert len(reads) == 4 and all("ai_requests" in q for q in reads)
    assert all("selection_json" not in q for q in reads[1:3])


def test_preference_edits_check_revision_before_target_and_trim_without_enabling(client):
    roots = {r["code"]: r["root_folder_id"] for r in client.get("/api/v1/sections").json()["data"]["items"]}
    path = "/ai/classification/preferences"
    for folder, error in [(roots["inbox"], "归类目标请选择工作、学习或生活目录"),
                          (roots["work"], "请输入分类关键词")]:
        result = post(client, path, keyword="   ", folder_id=folder)
        assert result.status_code == 422 and result.json()["error"]["message"] == error
    row = post(client, path, keyword="  科学  ", folder_id=roots["work"]).json()["data"]
    url = "/api/v1" + path + "/" + row["id"]
    assert client.get("/api/v1" + path).json()["data"]["items"][0]["keyword"] == "科学"
    state = dict(operation_id=uid(), library_epoch=client.epoch, enabled=False)
    assert client.put(url + "/state", json=state).status_code == 200
    old = dict(operation_id=uid(), library_epoch=client.epoch, keyword=" ", folder_id=uid(), expected_revision="1")
    assert client.put(url, json=old).status_code == 409
    current = dict(old, operation_id=uid(), keyword="  中文  ", folder_id=roots["life"], expected_revision="2")
    for _ in range(2):
        assert client.put(url, json=current).json()["data"] == row
    actual = client.get("/api/v1" + path).json()["data"]["items"][0]
    assert actual["keyword"] == "中文" and actual["revision"] == "3"
    assert actual["folder_id"] == roots["life"] and not actual["enabled"]


def test_preferences_are_explicit_and_removable(client, db):
    root = next(
        r["root_folder_id"]
        for r in client.get("/api/v1/sections").json()["data"]["items"]
        if r["code"] == "work"
    )
    target = post(client, "/folders", parent_id=root, name="数据库").json()["data"]
    p = post(
        client, "/ai/classification/preferences", keyword="连接池", folder_id=target["id"]
    ).json()["data"]
    assert client.get("/api/v1/ai/classification/preferences").json()["data"]["items"][0]["enabled"]
    endpoint = f"/api/v1/ai/classification/preferences/{p['id']}"
    payload = {
        "operation_id": uid(),
        "library_epoch": client.epoch,
        "keyword": "超时",
        "folder_id": target["id"],
        "expected_revision": "1",
    }
    assert client.put(endpoint, json=payload).status_code == 200
    payload["operation_id"] = uid()
    assert client.put(endpoint, json=payload).status_code == 409
    actual = client.get("/api/v1/ai/classification/preferences").json()["data"]["items"][0]
    assert actual["keyword"] == "超时" and actual["updated_at"] and actual["revision"] == "2"
    for revision, enabled in (("2", False), ("3", True)):
        change = client.put(endpoint + "/state", json={
            "operation_id": uid(), "library_epoch": client.epoch,
            "expected_revision": revision, "enabled": enabled,
        })
        assert change.is_success, change.text
        rows = client.get("/api/v1/ai/classification/preferences").json()["data"]["items"]
        assert rows[0]["enabled"] is enabled
    assert client.put(endpoint, json={k: v for k, v in payload.items()
                                     if k != "expected_revision"}).status_code == 422
    toggle = dict(operation_id=uid(), library_epoch=client.epoch, enabled=False)
    assert client.put(endpoint + "/state", json=dict(toggle, expected_revision="3")).status_code == 409
    assert client.put(endpoint + "/state", json=toggle).status_code == 200
    rows = client.get("/api/v1/ai/classification/preferences").json()["data"]["items"]
    assert rows[0]["revision"] == "5" and rows[0]["enabled"] is False
    post(client, f"/ai/classification/preferences/{p['id']}/delete")
    assert client.put(endpoint + "/state", json=dict(toggle, operation_id=uid())).status_code == 404
    assert client.put(endpoint, json=dict(payload, operation_id=uid())).status_code == 404
    assert not client.get("/api/v1/ai/classification/preferences").json()["data"]["items"]
