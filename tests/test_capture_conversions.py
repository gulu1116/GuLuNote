from sqlalchemy import select

from app.core.types import uid
from app.modules.captures.schema import conversions
from app.modules.tasks.schema import tasks
from test_capture_records import API, command, data, expected, scope


def capture(client, text):
    data(client.post(API + "/captures", json=command(scope(client), body=text)))
    return data(client.get(API + "/captures?manage=true"))["items"][0]


def group(client, sid, kind="capture"):
    return data(client.get(API + "/inline-todos", params={
        "source_type": kind, "source_id": sid}))["items"][0]


def prepare(client, source, *, kind="capture", target="task", line=None, another=False, fields=None):
    payload = {**expected(source), "source_id": source["id"], "source_type": kind,
               "target_type": target, "fields": fields or {}, "another": another,
               "asset_ids": [a["id"] for a in source.get("assets", [])]}
    if line:
        payload.update(block_id=line["block_id"], line_id=line["line_id"],
                       line_hash=line["line_hash"], checked_before=line["checked"])
    preview = data(client.post(API + "/conversions/preview", json=payload))
    return {**payload, "operation_id": uid(), "preview_token": preview["preview_token"]}


def undo(client, row):
    path = API + "/conversions/" + row["conversion_id"]
    state = data(client.get(path))
    return data(client.post(path + "/undo", json=expected(state)))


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
