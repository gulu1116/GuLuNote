import pytest
from sqlalchemy import select

from app.core.types import uid
from app.modules.assets.schema import assets, refs
from app.modules.captures.schema import conversions
from app.modules.tasks.schema import tasks
from api_client import API, data, edit_scope, expected, post
from settings_commands import configure
from trash_commands import recycle
from capture_commands import command, group, prepare, scope, upload_image
from project_commands import view


def capture(client, text):
    data(client.post(API + "/captures", json=command(scope(client), body=text)))
    return data(client.get(API + "/captures?manage=true"))["items"][0]


def undo(client, row):
    path = API + "/conversions/" + row["conversion_id"]
    state = data(client.get(path))
    return data(client.post(path + "/undo", json=expected(state)))


def test_conversion_previews_and_writes_keep_distinct_authorization_errors(client, db):
    source = capture(client, "核对权限")
    conversion = prepare(client, source)
    preview = {k: v for k, v in conversion.items() if k != "preview_token"}
    period = dict(scope(client), operation_id=uid(), action="blank")
    for path, body, review in (
        ("/conversions/preview", preview, True),
        ("/captures/" + source["id"] + "/time-preview", expected(source), True),
        ("/conversions", conversion, False),
        ("/periods/month/2026-12-29", period, False),
    ):
        for field in ("library_id", "library_epoch"):
            wrong = client.post(API + path, json={**body, field: uid(), "authorization_version": "0"})
            message = "Reconnect to the library" if review else "Export the draft before reconnecting"
            assert wrong.status_code == 409 and wrong.json()["error"]["message"] == message
        stale = client.post(API + path, json={**body, "authorization_version": "0"})
        message = "Check permissions" if review else "Refresh permissions and confirm again"
        assert stale.status_code == 403 and stale.json()["error"]["message"] == message
        missing = {k: v for k, v in body.items() if k != "authorization_version"}
        assert client.post(API + path, json=missing).status_code == 422
    with db.engine.connect() as c:
        assert not c.scalar(select(conversions.c.id))
    created = data(client.post(API + "/conversions", json=conversion))
    assert data(client.post(API + "/conversions", json=conversion)) == created


def test_note_conversion_checks_inline_access_once_per_preview_and_commit(client, monkeypatch):
    from app.modules.captures import access

    note = data(post(client, "/notes", title="核对权限", markdown="- [ ] 工作"))
    doc = group(client, note["id"], "note")
    checks = []
    permit = access.permit

    def record(tx, key):
        checks.append(key)
        permit(tx, key)

    monkeypatch.setattr(access, "permit", record)
    cmd = prepare(client, doc["origin"], kind="note", line=doc["items"][0])
    assert checks == ["inline_todos"]
    checks.clear()
    data(client.post(API + "/conversions", json=cmd))
    assert checks == ["inline_todos"]


def test_retry_and_later_task_edit(client, db):
    source = capture(client, "转任务\n保留所有原文")
    cmd = prepare(client, source)
    url = API + "/conversions"
    assert client.post(url, json={**cmd, "fields": {"title": "改写"}}).status_code == 409
    result = data(client.post(url, json=cmd))
    assert data(client.post(url, json=cmd)) == result
    task_url = API + "/tasks/" + result["target_id"]
    task = data(client.get(task_url))
    assert task["title"] == "转任务" and task["description"] == source["markdown"]
    assert task["status"] == "Doing" and task["plan_kind"] == "none"
    assert not task["start_at"] and not task["end_at"]
    current = data(client.get(API + "/captures"))["items"][0]
    assert current["processed"] and current["targets"][0]["target_id"] == task["id"]
    assert data(client.post(url, json=prepare(client, current)))["target_id"] == task["id"]
    data(client.patch(task_url, json={**expected(task), "fields": {"title": "后来编辑"}}))
    with db.engine.connect() as conn:
        assert len(conn.execute(select(tasks)).all()) == len(conn.execute(select(conversions)).all()) == 1
    assert not undo(client, result)["recycled"]
    assert data(client.get(task_url))["title"] == "后来编辑"
    current = data(client.get(API + "/captures"))["items"][0]
    assert current["markdown"] == source["markdown"] and not current["processed"] and not current["targets"]


@pytest.mark.parametrize("kind", ["note", "capture"])
def test_conversion_targets_the_original_row_after_trimmed_whitespace(client, kind):
    text = "# 标题\r\n\r\n> \u3000\r\n> \f\r\n> [ ] 甲\r\n> [ ] 乙\r\n\r\n~~~\r\n> [ ] 甲\r\n~~~"
    if kind == "note":
        source = data(client.post(API + "/notes", json={
            **scope(client), "operation_id": uid(), "title": "定位", "markdown": text,
        }))
    else:
        source = capture(client, text)
    doc = group(client, source["id"], kind)
    assert [(r["excerpt"], r["position"]) for r in doc["items"]] == [("甲", 4), ("乙", 5)]
    cmd = prepare(client, doc["origin"], kind=kind, line=doc["items"][0])
    result = data(client.post(API + "/conversions", json=cmd))
    saved = group(client, source["id"], kind)
    assert saved["origin"]["markdown"] == text.replace("[ ] 甲", "[x] 甲", 1)
    assert undo(client, result)["recycled"]
    assert group(client, source["id"], kind)["origin"]["markdown"] == text


def test_selected_line_undo_and_second_target(client):
    source = capture(client, "- [ ] 同名\n- [x] 同名")
    url = API + "/conversions"
    for index in (0, 1):
        doc = group(client, source["id"])
        item = doc["items"][index]
        bound = data(client.get(API + "/day-records/" + source["day_key"]))["items"][0]
        assert bound["checkboxes"][index]["line_id"] == item["line_id"]
        cmd = prepare(client, doc["origin"], line=item)
        result = data(client.post(url, json=cmd))
        assert result["checked_before"] is bool(index)
        assert data(client.get(API + "/inline-todos"))["total"] == 1
        assert undo(client, result)["recycled"]
        assert data(client.get(API + "/inline-todos"))["total"] == 2
        assert group(client, source["id"])["origin"]["markdown"] == source["markdown"]
        assert client.post(url, json=cmd).status_code == 404
        assert client.get(API + "/operations/" + cmd["operation_id"],
                          params={"library_epoch": cmd["library_epoch"]}).status_code == 404
    doc = group(client, source["id"])
    one = data(client.post(url, json=prepare(client, doc["origin"], target="note",
                                             fields={"note_type": "Idea"})))
    note = data(client.get(API + "/notes/" + one["target_id"]))
    assert note["note_type"] == "Idea" and note["markdown"] == source["markdown"]
    two = data(client.post(url, json=prepare(client, group(client, source["id"])["origin"], another=True)))
    assert two["target_id"] != one["target_id"]
    data(client.post(API + "/notes", json={**scope(client), "operation_id": uid(), "title": "另加引用",
        "markdown": "[引用](note:" + one["target_id"] + ")"}))
    assert not undo(client, one)["recycled"]
    assert data(client.get(API + "/notes/" + one["target_id"]))["id"] == note["id"]


def test_unknown_checkbox_conflicts_without_rescanning_the_document(client, monkeypatch):
    from app.modules.captures import inline

    source = capture(client, "> [ ] 事项\n" * 25)
    row = group(client, source["id"])["items"][0]
    command = prepare(client, source, line=row)
    scans = []
    parse = inline.checkboxes

    def record(text):
        scans.append(text)
        return parse(text)

    monkeypatch.setattr(inline, "checkboxes", record)
    response = client.post(API + "/conversions", json={**command, "line_id": uid()})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REVISION_CONFLICT"
    assert not scans
    assert group(client, source["id"])["origin"]["markdown"] == source["markdown"]


def test_concurrent_line_change_and_document_reorder(client):
    note = data(client.post(API + "/notes", json={**scope(client), "operation_id": uid(),
        "title": "行定位", "markdown": "- [ ] A\n- [ ] B\n- [ ] A\n\n~~~\n- [ ] code\n~~~"}))
    doc = group(client, note["id"], "note")
    assert doc["total"] == 3
    stale = prepare(client, doc["origin"], kind="note", line=doc["items"][2])
    selected = doc["items"][1]
    path = API + "/notes/" + note["id"]
    def save(n, text):
        data(client.put(path + "/content", json={**scope(client), "operation_id": uid(),
            "writer_id": uid(), "client_seq": "1", "base_revision": n["revision"],
            "base_content_hash": n["content_hash"], "edit_token": n["edit_token"],
            "title": n["title"], "markdown": text, "save_kind": "auto"}))
    save(note, "- [ ] B\n- [ ] A\n- [ ] A\n- [ ] 已改")
    assert client.post(API + "/conversions", json=stale).status_code == 409
    doc = group(client, note["id"], "note")
    assert doc["items"][0]["line_id"] == selected["line_id"]
    cmd = prepare(client, doc["origin"], kind="note", line=doc["items"][0], fields={"note_ids":[note["id"]]})
    result = data(client.post(API + "/conversions", json=cmd))
    current = data(client.get(path))
    assert current["markdown"].startswith("- [x] B\n- [ ] A")
    save(current, "- [ ] A\n- [x] B\n- [ ] A\n- [ ] 已改")
    assert data(client.get(API + "/inline-todos"))["total"] == 3
    task_url = API + "/tasks/" + result["target_id"]
    task = data(client.get(task_url))
    assert task["note_ids"] == [note["id"]]
    data(client.put(task_url + "/completion", json={**expected(task), "completed": True}))
    assert data(client.get(task_url))["status"] == "Done"
    assert not undo(client, result)["recycled"]
    assert data(client.get(path))["markdown"] == "- [ ] A\n- [ ] B\n- [ ] A\n- [ ] 已改"


def test_conversion_batches_link_checks_and_keeps_the_signed_order(client, sql_calls):
    ids = [data(post(client, "/notes", title=f"目标{i}", markdown="正文" * 500))["id"] for i in range(12)]
    source = capture(client, "新任务")
    links = ids[::-1] + [ids[3], ids[1]]

    def preview(note_ids):
        sql_calls.clear()
        result = prepare(client, source, fields={"note_ids": note_ids})
        return result, list(sql_calls)

    _, empty = preview([])
    cmd, batch = preview(links)
    assert len(batch) == len(empty) + 1
    assert sum("notes.markdown" in q for q in batch) == sum("notes.markdown" in q for q in empty)
    changed = {**cmd, "operation_id": uid(), "fields": {"note_ids": sorted(links)}}
    response = client.post(API + "/conversions", json=changed)
    assert response.status_code == 409 and response.json()["error"]["code"] == "PREVIEW_CHANGED"
    sql_calls.clear()
    created = data(client.post(API + "/conversions", json=cmd))
    checks = [q for q in sql_calls if q.startswith("SELECT notes.id,") and "FROM notes " in q]
    assert len(checks) == 1 and checks[0] in batch
    assert "notes.revision" in checks[0] and "notes.markdown" not in checks[0]
    task = data(client.get(API + "/tasks/" + created["target_id"]))
    assert task["note_ids"] == sorted(ids)
    assert data(client.post(API + "/conversions", json=cmd)) == created


@pytest.mark.parametrize("kind, count", [("Idea", 0), (None, 2), ("Idea", 2)])
def test_note_conversion_preserves_initial_metadata_event_and_checks_tags_once(client, db, sql_calls, kind, count):
    from app.infrastructure.schema import events

    source = capture(client, "速记转笔记\n保留正文")
    ids = [data(post(client, "/tags", name="标记" + str(i)))["id"] for i in range(count)]
    fields = {"note_type": kind, "tag_ids": ids}
    cmd = prepare(client, source, target="note", fields=fields)
    url = API + "/conversions"
    sql_calls.clear()
    created = data(client.post(url, json=cmd))
    assert created["target_revision"] == "2"
    assert sum("FROM tags" in sql for sql in sql_calls) == bool(count)
    assert all("period_bindings" in sql for sql in sql_calls if "notes.markdown" in sql)
    sql_calls.clear()
    assert data(client.post(url, json=cmd)) == created
    assert not any("notes.markdown" in sql for sql in sql_calls)
    nid = created["target_id"]
    note = data(client.get(API + "/notes/" + nid))
    assert note["note_type"] == kind and note["markdown"] == source["markdown"]
    assert note["tag_ids"] == sorted(ids) and note["revision"] == "2"
    with db.engine.connect() as c:
        changes = c.execute(select(events.c.action, events.c.delta).where(
            events.c.entity_type == "note", events.c.entity_id == nid,
        ).order_by(events.c.after_revision)).all()
    delta = {"note_type": [None, kind]} if kind else {}
    if ids:
        delta["tag_ids"] = [[], sorted(ids)]
    assert [action for action, _ in changes] == ["create", "metadata"]
    assert changes[-1].delta == delta
    assert undo(client, created)["recycled"]


def test_note_conversion_rejects_removed_or_duplicate_tag_before_creating_any_note(client, db):
    from app.modules.notes.schema import notes

    source = capture(client, "标签已移除")
    tid = data(post(client, "/tags", name="旧标签"))["id"]
    with db.engine.connect() as c:
        before = set(c.scalars(select(notes.c.id)))
    cmd = prepare(client, source, target="note", fields={"tag_ids": [tid]})
    url = API + "/conversions"
    duplicate = {**cmd, "fields": {"tag_ids": [tid, tid]}}
    assert client.post(url, json=duplicate).status_code == 422
    data(post(client, f"/tags/{tid}/delete", expected_revision="1"))
    assert client.post(url, json=cmd).status_code == 422
    with db.engine.connect() as c:
        assert set(c.scalars(select(notes.c.id))) == before and not c.scalar(select(conversions.c.id))
    assert not data(client.get(API + "/captures"))["items"][0]["processed"]


def test_empty_conversion_tags_are_signed_without_fetching_the_tag_table(client, sql_calls):
    source = capture(client, "笔记")
    sql_calls.clear()
    cmd = prepare(client, source, target="note", fields={"tag_ids": []})
    assert not any("FROM tags" in q for q in sql_calls)
    created = data(client.post(API + "/conversions", json=cmd))
    assert data(client.get(API + "/notes/" + created["target_id"]))["tag_ids"] == []


def test_linked_notes_are_rechecked_on_confirm_with_original_failure_order(client):
    doc = data(post(client, "/notes", title="关联", markdown="不可改"))
    key = doc["id"]
    source = capture(client, "待转换")
    cmd = prepare(client, source, fields={"note_ids": [key, key]})
    url = API + "/notes/" + key
    doc = data(client.get(url))
    edited = data(client.patch(url + "/metadata", json={
        **edit_scope(doc), "expected_revision": doc["revision"], "operation_id": uid(), "title": "新标题",
    }))
    refused = client.post(API + "/conversions", json=cmd)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "PREVIEW_CHANGED"
    renewed = prepare(client, source, fields={"note_ids": [key, key]})
    data(recycle(client, "note", key, edited["revision"]))
    deleted = client.post(API + "/conversions", json=renewed)
    assert deleted.status_code == 410 and deleted.json()["error"]["code"] == "NOTE_DELETED"
    missing = uid()
    for links, code in (([key, missing], "NOTE_DELETED"), ([missing, key], "NOT_FOUND")):
        changed = {**renewed, "operation_id": uid(), "fields": {"note_ids": links}}
        response = client.post(API + "/conversions", json=changed)
        assert response.json()["error"]["code"] == code
    assert not data(client.get(API + "/tasks"))["items"]
    assert data(client.get(API + "/captures?manage=true"))["items"][0]["markdown"] == source["markdown"]


def test_inline_document_groups_and_tool_scope(client):
    origin = scope(client)
    section = data(client.get(API + "/bootstrap"))["sections"][0]
    tool = data(client.post(API + "/folders", json={
        **origin, "operation_id": uid(), "parent_id": section["root_folder_id"], "name": "工具区"}))
    for index in range(12):
        note = data(client.post(API + "/notes", json={
            **origin, "operation_id": uid(), "folder_id": tool["id"] if index == 11 else None,
            "title": f"文档{index}", "markdown": "> - [ ] 实际待办\n\n~~~\n- [ ] 示例\n~~~"}))
    assert group(client, note["id"], "note")["total"] == 1
    listing = data(client.get(API + "/inline-todos"))
    assert listing["total"] == listing["pending"] == len(listing["items"]) == 11
    doc = listing["items"][0]
    cmd = prepare(client, doc["origin"], kind="note", line=doc["items"][0])
    data(client.post(API + "/conversions", json=cmd))
    assert data(client.get(API + "/inline-todos"))["total"] == 10
    assert len(data(client.get(API + "/tasks"))["items"]) == 1


def test_disabled_note_index_is_untouched_until_reopened_and_empty_enabled_edit_clears_it(client, db):
    from unittest.mock import patch
    from app.modules.captures.schema import inline_todos
    from app.modules.notes.document_parser import parser
    from note_commands import edit

    note = data(post(client, "/notes", title="检查", markdown="- [ ] 旧内容"))
    nid = note["id"]

    def stored():
        with db.engine.connect() as conn:
            return conn.execute(select(
                inline_todos.c.line_id, inline_todos.c.excerpt, inline_todos.c.checked,
            ).where(inline_todos.c.source_id == nid)).all()

    first, = stored()
    assert first.excerpt == "旧内容"
    configure(client, inline_todos_enabled=False)
    with patch.object(parser, "parse", wraps=parser.parse) as parsed:
        edit(client, note, "- [x] 新内容", save_kind="manual")
        parsed.assert_not_called()
    assert stored() == [first]
    assert client.get(API + "/inline-todos").status_code == 403
    configure(client, inline_todos_enabled=True)
    refreshed, = group(client, nid, "note")["items"]
    assert refreshed["excerpt"] == "新内容" and refreshed["checked"]
    assert refreshed["line_id"] != first.line_id
    assert stored() == [(refreshed["line_id"], "新内容", True)]
    edit(client, note, "删除复选框")
    assert not stored()
    assert not group(client, nid, "note")["items"]


def test_inline_rebuild_after_disabled_scanning_preserves_distinct_sources(client):
    configure(client, inline_todos_enabled=False)
    origin = scope(client)
    body = "- [ ] 同名\n- [x] 同名\n\n```\n- [ ] 示例\n```"
    payload = command(origin, body=body)
    data(client.post(API + "/captures", json=payload))
    note = data(client.post(API + "/notes", json={
        **origin, "operation_id": uid(), "title": "同名", "markdown": body,
    }))
    url = API + "/inline-todos"
    assert client.get(url).status_code == 403
    configure(client, inline_todos_enabled=True)
    pending = data(client.get(API + "/captures"))["items"][0]
    assert [item["line_id"] for item in pending["checkboxes"]] == [None, None]
    listing = data(client.get(url))
    assert listing == data(client.get(url))
    assert listing["total"] == 4 and listing["pending"] == 2
    assert {doc["source_id"] for doc in listing["items"]} == {note["id"], payload["capture_id"]}
    assert len({line["line_id"] for doc in listing["items"] for line in doc["items"]}) == 4
    for doc in listing["items"]:
        assert doc == group(client, doc["source_id"], doc["source_type"])
        assert [line["checked"] for line in doc["items"]] == [False, True]


def test_moved_same_text_keeps_link_without_authorizing_undo_write(client):
    source = capture(client, "- [ ] 同名\n- [ ] 同名")
    doc = group(client, source["id"])
    line = doc["items"][0]
    created = data(client.post(API + "/conversions", json=prepare(client, source, line=line)))
    current = group(client, source["id"])["origin"]
    reordered = "补一段说明\n\n- [ ] 同名\n- [x] 同名"
    data(client.patch(API + "/captures/" + source["id"],
                      json={**expected(current), "markdown": reordered}))
    active = data(client.get(API + "/inline-todos"))
    assert active["total"] == 1 and not active["items"][0]["items"][0]["checked"]
    assert undo(client, created)["recycled"]
    state = group(client, source["id"])["origin"]
    assert not state["processed"]
    assert state["markdown"] == reordered
    assert not state["targets"]


def test_reordered_same_text_under_distinct_headings_keeps_undo_anchor(client):
    source = capture(client, "# 甲\n- [ ] 同名\n# 乙\n- [ ] 同名")
    line = group(client, source["id"])["items"][0]
    created = data(client.post(API + "/conversions", json=prepare(client, source, line=line)))
    current = group(client, source["id"])["origin"]
    reordered = "# 乙\n- [ ] 同名\n# 甲\n- [x] 同名"
    data(client.patch(API + "/captures/" + source["id"],
                      json={**expected(current), "markdown": reordered}))
    moved = group(client, source["id"])["items"][1]
    assert (moved["line_id"], moved["block_id"]) == (line["line_id"], line["block_id"])
    assert undo(client, created)["recycled"]
    state = group(client, source["id"])["origin"]
    assert state["markdown"] == reordered.replace("[x]", "[ ]")


def test_undo_keeps_explicit_later_checkbox_and_processed_edits(client):
    source = capture(client, "- [ ] 完成")
    doc = group(client, source["id"])
    cmd = prepare(client, source, line=doc["items"][0])
    created = data(client.post(API + "/conversions", json=cmd))
    for checked in (False, True):
        current = group(client, source["id"])["origin"]
        markdown = "- [x] 完成" if checked else "- [ ] 完成"
        data(client.patch(API + "/captures/" + source["id"],
                          json={**expected(current), "processed": checked, "markdown": markdown}))
    assert data(client.get(API + "/inline-todos"))["total"] == 0
    assert undo(client, created)["recycled"]
    state = group(client, source["id"])["origin"]
    assert state["processed"] and state["markdown"] == "- [x] 完成"


def test_unicode_separator_in_text_is_not_a_markdown_line_break(client):
    text = "说明\u2028- [ ] 甲\r\n- [ ] 乙"
    source = capture(client, text)
    doc = group(client, source["id"])
    assert [r["excerpt"] for r in doc["items"]] == ["乙"]
    cmd = prepare(client, source, line=doc["items"][0])
    result = data(client.post(API + "/conversions", json=cmd))
    assert group(client, source["id"])["origin"]["markdown"] == text.replace("[ ] 乙", "[x] 乙")
    assert undo(client, result)["recycled"]
    assert group(client, source["id"])["origin"]["markdown"] == text


def test_undo_cannot_follow_swapped_checks_between_identical_note_lines(client):
    original = "# 清单\n第一段说明\n\n- [ ] 同名\n\n第二段说明\n\n- [ ] 同名"
    note = data(client.post(API + "/notes", json={**scope(client), "operation_id": uid(),
        "title": "重名行", "markdown": original}))
    path = API + "/notes/" + note["id"]
    doc = group(client, note["id"], "note")
    line = doc["items"][1]
    cmd = prepare(client, doc["origin"], kind="note", line=line)
    result = data(client.post(API + "/conversions", json=cmd))
    current = data(client.get(path))
    assert current["markdown"] == original.removesuffix("[ ] 同名") + "[x] 同名"
    promoted = group(client, note["id"], "note")["items"][1]
    assert (promoted["line_id"], promoted["block_id"]) == (line["line_id"], line["block_id"])

    conversion = API + "/conversions/" + result["conversion_id"]
    stale = expected(data(client.get(conversion)))
    edited = original.replace("[ ]", "[x]", 1)
    data(client.put(path + "/content", json={**scope(client), "operation_id": uid(),
        "writer_id": uid(), "client_seq": "1", "base_revision": current["revision"],
        "base_content_hash": current["content_hash"], "edit_token": current["edit_token"],
        "title": current["title"], "markdown": edited, "save_kind": "auto"}))
    after = group(client, note["id"], "note")
    assert after["origin"]["markdown"] == edited
    assert after["origin"]["targets"][0]["target_id"] == result["target_id"]
    assert client.post(conversion + "/undo", json=stale).status_code == 409
    assert data(client.get(conversion))["available"]
    assert undo(client, result)["recycled"]
    assert data(client.get(path))["markdown"] == edited
    assert after["items"][1]["line_id"] == line["line_id"]
    assert line["block_id"] not in {item["block_id"] for item in after["items"]}


@pytest.mark.parametrize("target", ["note", "task"])
@pytest.mark.parametrize("inline_image", [None, "direct", "reference"])
def test_note_conversion_only_carries_signed_line_and_its_original(client, db, target, inline_image):
    origin = scope(client)
    note = data(client.post(API + "/notes", json={**origin, "operation_id": uid(), "title": "图文"}))
    path = API + "/notes/" + note["id"]
    _, adjacent = upload_image(client, origin, None, "red", note_id=note["id"])
    _, selected = upload_image(client, origin, None, "blue", note_id=note["id"])
    aid = selected["asset_id"]
    download = API + "/assets/" + aid + "/download"
    text = "选中事项" + (f" ![原图](asset:{aid})" if inline_image else "")
    side = f"旁路正文 ![红图](asset:{adjacent['asset_id']})"
    if not inline_image:
        side += f" ![蓝图](asset:{aid})"
    if inline_image == "reference":
        text = "选中事项 ![原图][ref]"
        side += f"\n\n[ref]: asset:{aid}\n[other]: asset:{adjacent['asset_id']}"
    body = f"前言\n\n- [ ] {text}\n\n{side}"
    data(client.put(path + "/content", json={**origin, "operation_id": uid(),
        "writer_id": uid(), "client_seq": "1", "base_revision": note["revision"],
        "base_content_hash": note["content_hash"], "edit_token": note["edit_token"],
        "title": note["title"], "markdown": body, "save_kind": "auto"}))
    doc = group(client, note["id"], "note")
    cmd = prepare(client, doc["origin"], kind="note", target=target, line=doc["items"][0])
    preview = data(client.post(API + "/conversions/preview", json={
        k: v for k, v in cmd.items() if k != "preview_token"}))
    url = API + "/conversions"
    assert client.post(url, json={**cmd, "asset_ids": [adjacent["asset_id"]]}).status_code == 409
    result = data(client.post(url, json=cmd))
    assert data(client.post(url, json=cmd)) == result
    current = data(client.get(API + f"/{target}s/" + result["target_id"]))
    expected_body = text.replace("asset:" + aid, download)
    if inline_image == "reference":
        expected_body += "\n\n[REF]: " + download
    assert current["markdown" if target == "note" else "description"] == expected_body
    assert preview["markdown"] == expected_body
    assert [a["id"] for a in preview["assets"]] == ([aid] if inline_image else [])
    with db.engine.connect() as conn:
        assert conn.scalars(select(assets.c.owner_note_id)).all() == [note["id"]] * 2
        held = conn.scalars(select(refs.c.asset_id).where(
            refs.c.ref_kind == "conversion", refs.c.ref_owner_id == result["conversion_id"])).all()
        assert held == ([aid] if inline_image else [])
        assert len(conn.execute(select(conversions)).all()) == 1
    assert data(client.get(path))["markdown"] == body.replace("[ ]", "[x]", 1)
    assert client.get(download).status_code == 200
    token = data(client.post(API + "/recycle-previews", json={**origin, "operation_id": uid(),
        "target_type": "note", "target_id": note["id"]}))
    data(client.post(path + "/trash", json={**expected(data(client.get(path))),
                                           "preview_token": token["preview_token"]}))
    assert client.get(download).status_code in (404, 410)
    assert client.post(url, json=cmd).status_code in (404, 410)


def test_capture_attachment_only_follows_whole_record(client):
    payload = command(scope(client), body="- [ ] 选中\n\n普通文字")
    _, image = upload_image(client, scope(client), payload["capture_id"], "red")
    aid = image["asset_id"]
    data(client.post(API + "/captures", json={**payload, "asset_ids": [aid]}))
    doc = group(client, payload["capture_id"])
    line = doc["items"][0]
    single = data(client.post(API + "/conversions", json=prepare(client, doc["origin"], line=line)))
    assert data(client.get(API + "/tasks/" + single["target_id"]))["description"] == "选中"
    current = group(client, payload["capture_id"])["origin"]
    whole = data(client.post(API + "/conversions", json=prepare(client, current, target="note")))
    note = data(client.get(API + "/notes/" + whole["target_id"]))
    assert note["markdown"] == current["markdown"] + f"\n\n[附件 · red.png](/api/v1/assets/{aid}/download)"


def test_capture_project_retry_and_unlink(client):
    source = capture(client, "开题准备\n整理大纲")
    cmd = prepare(client, source, target="project")
    result = data(client.post(API + "/conversions", json=cmd))
    assert data(client.post(API + "/conversions", json=cmd)) == result
    project, = view(client)["projects"]
    assert project["id"] == result["target_id"] and project["description"] == source["markdown"]
    assert not undo(client, result)["recycled"]
    assert view(client)["projects"][0]["id"] == project["id"]
