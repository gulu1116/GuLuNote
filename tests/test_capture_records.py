from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from app.core.types import uid
from api_client import API, data, expected, post
from settings_commands import configure
from trash_commands import recycle
from capture_commands import command, scope


def test_export_does_not_expand_a_second_diary_marker_inside_capture_text(client, db, tmp_path):
    import zipfile
    from app.worker.main import run_once

    payload = command(scope(client))
    for record in (payload, command(scope(client))):
        data(client.post(API + "/captures", json=record))
    diary = data(client.get(API + "/day-records/" + payload["day_key"]))
    first, second = diary["items"]
    example = "保留 `[速记](#capture-" + second["block_id"] + ")` 示例"
    data(client.patch(API + "/captures/" + first["id"], json={**expected(first), "markdown": example}))
    nid = diary["note_id"]
    original = data(client.get(API + "/notes/" + nid))["markdown"]
    result = data(post(client, "/exports", kind="note_markdown", target_ids=[nid]))
    assert run_once(db)
    bundle = tmp_path / "day.zip"
    bundle.write_bytes(client.get(API + "/transfers/" + result["transfer_id"] + "/download").content)
    with zipfile.ZipFile(bundle) as archive:
        path, = [p for p in archive.namelist() if p.endswith(".md")]
        text = archive.read(path).decode()
    assert example in text
    for item in (first, second):
        assert text.count("#capture-source-" + item["id"]) == 1
    assert data(client.get(API + "/notes/" + nid))["markdown"] == original


def test_import_changes_only_real_links_to_missing_capture_sources(client):
    record = command(scope(client))
    data(client.post(API + "/captures", json=record))
    active = f"[16:30](#capture-source-{record['capture_id']})"
    missing = f"[17:45](#capture-source-{uid()})"

    def body(link):
        return (f"> {active} {link} `{missing}` !{missing} \\{missing}\r\n"
                f"\r\n[说明](entry.md '标题 {missing}')\r\n\r\n"
                f'~~~md\r\n{missing}\r\n~~~\r\n\r\n<span title="{missing}">备注</span>\r\n')

    nid = data(post(client, "/imports/markdown", title="读入", markdown=body(missing)))["id"]
    assert data(client.get(API + "/notes/" + nid))["markdown"] == body("17:45")


def test_export_groups_diaries_without_expanding_markers_from_other_days(client, db, sql_calls):
    from sqlalchemy import select, update
    from app.modules.notes.schema import notes
    from app.modules.transfer.schema import transfers

    lib = scope(client)
    days = [data(client.post(API + "/captures", json=command(lib, i, f"原文 {i}"))) for i in range(1, 5)]
    markers = [f"[速记](#capture-{d['block_id']})" for d in days]
    ids = [day["note_id"] for day in days]
    # Copied links and padded aliases must not change ownership.
    with db.engine.begin() as conn:
        for i, nid in enumerate(ids):
            conn.execute(update(notes).where(notes.c.id == nid).values(
                markdown=f"{markers[i]}\r\n\r\n{markers[(i + 1) % len(days)]}"))
    ordinary = data(post(client, "/notes", title="示例", markdown=markers[0]))["id"]
    sql_calls.clear()
    result = data(post(client, "/exports", kind="note_markdown", target_ids=[*ids, ids[0] + " ", ordinary]))
    calls = [q for q in sql_calls if "JOIN capture_entries" in q]
    with db.engine.connect() as conn:
        snapshot = conn.scalar(select(transfers.c.payload_json).where(transfers.c.id == result["transfer_id"]))
        originals = dict(conn.execute(select(notes.c.id, notes.c.markdown).where(notes.c.id.in_(ids))).all())
    assert len(snapshot["notes"]) == len(ids) + 2
    for note in snapshot["notes"]:
        if note["id"] == ordinary:
            assert note["markdown"] == markers[0]
            continue
        i = ids.index(note["id"])
        expanded = f"[23:59](#capture-source-{days[i]['id']}) 原文 {i + 1}"
        assert note["markdown"] == originals[note["id"]].replace(markers[i], expanded)
    assert len(calls) == 1


def export_markdown(conn, lid, note_id, markdown):
    from app.modules.captures.diary import expand_diaries

    note = {"id": note_id, "markdown": markdown}
    expand_diaries(conn, lid, [note])
    return note["markdown"]


def test_day_exchange_preserves_duplicate_markers_and_checks_source_visibility(client, db):
    from app.modules.captures.diary import import_markdown

    lib = scope(client)
    cmd = command(lib)
    row = data(client.post(API + "/captures", json=cmd))
    entry = f"[速记](#capture-{row['block_id']})"
    source = f"[12:00](#capture-source-{cmd['capture_id']})"
    with db.engine.connect() as conn:
        for text in (entry + " " + entry, entry + " `" + entry + "`", "[速记](#capture-示\x00例)"):
            assert export_markdown(conn, lib["library_id"], row["note_id"], text) == text
        assert import_markdown(conn, lib["library_id"], source) == source
        assert import_markdown(conn, uid(), source) == "12:00"
    current = data(client.get(API + "/captures?manage=true"))["items"][0]
    data(client.post(API + "/captures/" + current["id"] + "/trash", json=expected(current)))
    with db.engine.connect() as conn:
        assert import_markdown(conn, lib["library_id"], source) == "12:00"
        assert export_markdown(conn, lib["library_id"], row["note_id"], entry) == entry


def test_day_export_only_fetches_unique_markers_in_markdown_order(client, sql_calls):
    lib = scope(client)
    def create(body):
        row = data(client.post(API + "/captures", json=command(lib, body=body)))
        return row["id"], f"[速记](#capture-{row['block_id']})", body, row["note_id"]

    _, one, _, nid = create("甲")
    _, two, _, _ = create("乙")
    reverse = sorted((create("丙"), create("丁")), reverse=True)
    with client.app.state.db.engine.connect() as conn:
        def expand(text):
            return export_markdown(conn, lib["library_id"], nid, text)

        sql_calls.clear()
        literal = f"{one} \n\n~~~md\n{one}\n{two}\n~~~\n"
        assert expand(literal) == literal
        assert not sql_calls
        text = "\r\n".join(link for _, link, _, _ in reverse)
        entries = "\r\n".join(f"[23:59](#capture-source-{cid}) {body}" for cid, _, body, _ in reverse)
        assert expand(text + "\r\n" + literal + two) == entries + "\r\n" + literal + two
        assert len(sql_calls) == 1
        assert "capture_entries.block_id IN" in sql_calls[0] and "captures.processed" not in sql_calls[0]


def test_day_import_reads_only_real_source_links_in_one_batch(client, sql_calls):
    from app.modules.captures.diary import import_markdown

    lib = scope(client)
    cmd = command(lib)
    data(client.post(API + "/captures", json=cmd))
    actual = f"[08:45](#capture-source-{cmd['capture_id']})"
    absent = [f"[08:00](#capture-source-{uid()})" for _ in range(40)]
    example = "`" + actual + " " + absent[0] + "`"
    with client.app.state.db.engine.connect() as conn:
        sql_calls.clear()
        assert import_markdown(conn, lib["library_id"], example) == example
        assert sql_calls == []
        body = example + "\r\n" + "\r\n".join(actual + " " + link for link in absent)
        assert import_markdown(conn, lib["library_id"], body) == example + "\r\n" + "\r\n".join(
            [actual + " 08:00"] * len(absent)
        )
        assert len(sql_calls) == 1 and "captures.body" not in sql_calls[0]


def test_capture_day_and_replay(client):
    url = API + "/captures"
    origin = scope(client)
    pair = [command(origin), command(origin)]
    path = API + "/day-records/" + pair[0]["day_key"]
    assert data(client.get(path))["note_id"] is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda payload: data(client.post(url, json=payload)), pair))
    assert results[0]["note_id"] and results[0]["note_id"] == results[1]["note_id"]
    for _ in range(3):
        response = client.post(url, json=pair[0])
        assert data(response) == results[0]
        assert response.headers["x-operation-replayed"] == "true"
    assert client.post(url, json={**pair[0], "markdown": "changed"}).status_code == 409
    assert client.post(url, json={**pair[0], "operation_id": uid(), "markdown": "changed"}).status_code == 409
    diary = data(client.get(path))
    ids = sorted(x["capture_id"] for x in pair)
    assert [x["id"] for x in diary["items"]] == ids
    assert [x["id"] for x in data(client.get(url))["items"]] == ids[::-1]
    first, second = diary["items"]
    data(client.patch(url + "/" + first["id"], json={**expected(first), "markdown": "只改一条"}))
    assert client.patch(url + "/" + first["id"], json={**expected(first), "markdown": "错改"}).status_code == 409
    assert [x["markdown"] for x in data(client.get(path))["items"]] == ["只改一条", "相同内容"]
    note_url = API + "/notes/" + diary["note_id"]
    note = data(client.get(note_url))
    body = note["markdown"].replace("[速记](#capture-" + second["block_id"] + ")", "手写")
    data(client.put(note_url + "/content", json={
        **origin, "operation_id": uid(), "edit_token": note["edit_token"],
        "base_revision": note["revision"], "base_content_hash": note["content_hash"],
        "writer_id": uid(), "client_seq": "1", "save_kind": "auto",
        "title": note["title"], "markdown": body,
    }))
    target = url + "/" + second["id"]
    broken = data(client.get(path))["items"][1]
    assert broken["projection_state"] == "missing_entry"
    assert client.post(target + "/trash", json=expected(broken)).status_code == 409
    data(client.post(target + "/attach-day", json={**expected(broken), "repair": "repair"}))
    assert "手写" in data(client.get(note_url))["markdown"]
    assert len(data(client.get(path))["items"]) == 2


def test_capture_edit_checks_and_signs_under_one_locked_head(client, sql_calls):
    origin = scope(client)
    cmd = command(origin)
    data(client.post(API + "/captures", json=cmd))
    path = API + "/captures"
    original, = data(client.get(path))["items"]
    url = path + "/" + original["id"]
    sql_calls.clear()
    receipt = data(client.patch(url, json=dict(expected(original), markdown="- [ ] 改写")))
    reads = [q for q in sql_calls if "library_heads.authorization_version" in q]
    assert len(reads) == 1 and "FOR UPDATE" in reads[0]
    current, = data(client.get(path))["items"]
    assert receipt == {k: current[k] for k in receipt}
    assert current["markdown"] == "- [ ] 改写"
    assert client.patch(url, json=dict(expected(original), processed=True)).status_code == 409
    assert data(client.get(path))["items"] == [current]


def test_capture_commands_check_hidden_entries_but_replays_only_check_visibility(client, sql_calls):
    origin = scope(client)
    command_data = command(origin)
    path = API + "/captures"
    first = data(client.post(path, json=command_data))
    sql_calls.clear()
    assert data(client.post(path, json=command_data)) == first
    assert not any("captures.body" in q for q in sql_calls)
    day = data(client.get(API + "/day-records/" + command_data["day_key"]))
    assert recycle(client, "note", day["note_id"], day["revision"]).is_success
    hidden, = data(client.get(path))["items"]
    assert hidden["block_id"] is None and hidden["projection_state"] == "trashed"
    url = path + "/" + first["id"] + "/trash"
    sql_calls.clear()
    assert client.post(url, json=expected(hidden)).status_code == 409
    assert not any("FROM capture_entries" in q for q in sql_calls)
    assert data(client.get(path))["items"] == [hidden]


def test_capture_reuses_unchanged_diary_and_returns_fresh_proofs(client, sql_calls):
    cmd = command(scope(client))
    data(client.post(API + "/captures", json=cmd))
    path = API + "/captures"
    current, = data(client.get(path))["items"]
    url = path + "/" + current["id"]
    for action, fields in (
        ("attach-day", {}), ("", {"processed": True}), ("", {"markdown": "今日"}),
        ("trash", {}), ("restore", {}),
    ):
        request = dict(expected(current), **fields)
        sql_calls.clear()
        changed = data(client.post(url + "/" + action, json=request) if action else client.patch(url, json=request))
        assert sum("notes.markdown" in q for q in sql_calls) == 1
        assert sum("FROM conversions" in q for q in sql_calls) == 1
        assert not any("FROM capture_entries" in q for q in sql_calls)
        if action == "attach-day":
            assert changed["revision"] == current["revision"]
        current, = data(client.get(path, params={"trash": action == "trash"}))["items"]
        assert changed == {k: current[k] for k in changed}


def test_changing_diary_preserves_the_capture_assets_and_targets(client, sql_calls):
    from capture_commands import prepare, upload_image

    lib = scope(client)
    start, end = command(lib, 3), command(lib, 2)
    _, upload = upload_image(client, lib, start["capture_id"], "purple")
    path = API + "/captures"
    data(client.post(path, json=dict(start, asset_ids=[upload["asset_id"]], timeline_only=True)))
    pending, = data(client.get(path))["items"]
    task = data(client.post(API + "/conversions", json=prepare(client, pending)))
    original, = data(client.get(path))["items"]
    assert original["targets"][0]["target_id"] == task["target_id"]
    assert original["assets"][0]["id"] == upload["asset_id"]
    url = path + "/" + original["id"]
    current = original
    for day in (start, end):
        args = expected(current)
        if day is end:
            args["captured_at"] = end["captured_at"]
            args["preview_token"] = data(client.post(url + "/time-preview", json=args))["preview_token"]
        sql_calls.clear()
        response = client.post(url + "/attach-day", json=args) if day is start else client.patch(url, json=args)
        receipt = data(response)
        assert sum("FROM conversions" in q for q in sql_calls) == 1
        assert sum("assets.capture_id" in q and "JOIN asset_refs" in q for q in sql_calls) == 1
        assert not any(q.startswith("SELECT") and "FROM capture_entries" in q for q in sql_calls)
        item, = data(client.get(API + "/day-records/" + day["day_key"]))["items"]
        assert item["projection_state"] == "attached" and item["note_id"] != current["note_id"]
        assert item["assets"] == original["assets"] and item["targets"] == original["targets"]
        assert receipt == {key: item[key] for key in receipt}
        current = item


def test_capture_attachment_validates_once_then_signs_the_saved_diary(client, sql_calls):
    lib = scope(client)
    cmd = command(lib)
    path = API + "/day-records/" + cmd["day_key"]
    opened = data(client.post(path + "/open", json={**lib, "operation_id": uid()}))
    sql_calls.clear()
    item = data(client.post(API + "/captures", json=cmd))
    assert item["note_id"] == opened["note_id"]
    assert sum("FROM capture_entries" in q for q in sql_calls) == 1
    assert sum("FROM period_bindings" in q for q in sql_calls) == 2
    assert sum("notes.markdown" in q for q in sql_calls) == 2
    diary = data(client.get(path))
    current, = diary["items"]
    assert current["edit_token"] == item["edit_token"]
    url = API + "/captures/" + current["id"] + "/attach-day"
    assert client.post(url, json=dict(expected(current), repair="detach")).status_code == 409
    assert data(client.get(path)) == diary
    data(recycle(client, "note", diary["note_id"], diary["revision"]))
    original, = data(client.get(API + "/captures"))["items"]
    assert original["projection_state"] == "trashed"
    replaced = data(client.post(url, json=dict(expected(original), repair="replace")))
    assert replaced["note_id"] != opened["note_id"]
    latest, = data(client.get(path))["items"]
    assert latest["id"] == current["id"] and latest["markdown"] == current["markdown"]
    assert latest["edit_token"] == replaced["edit_token"] and latest["projection_state"] == "attached"


def test_rolled_back_attach_never_publishes_an_entry_in_the_capture_receipt(client, monkeypatch):
    from app.core.errors import Problem
    from app.modules.captures import service

    cmd = command(scope(client))
    url = API + "/captures"
    first = data(client.post(url, json=command(scope(client))))
    path = API + "/day-records/by-note/" + first["note_id"]
    before = data(client.get(path))

    def fail_progress(*args, **kwargs):
        raise Problem("REVISION_CONFLICT", "rollback")

    monkeypatch.setattr(service, "record", fail_progress)
    saved = data(client.post(url, json=cmd))
    assert saved["projection_state"] == "pending" and saved["block_id"] is None
    assert data(client.get(path)) == before
    current = next(row for row in data(client.get(url))["items"] if row["id"] == saved["id"])
    assert saved == {key: current[key] for key in saved}
    assert data(client.post(url, json=cmd)) == saved


def test_capture_reusing_an_intact_orphan_entry_keeps_the_diary_unchanged(client, db):
    from sqlalchemy import update
    from app.modules.captures.schema import capture_entries

    lib = scope(client)
    existing = data(client.post(API + "/captures", json=command(lib)))
    payload = command(lib, body="新速记")
    with db.engine.begin() as conn:
        conn.execute(update(capture_entries).where(capture_entries.c.capture_id == existing["id"])
                     .values(capture_id=payload["capture_id"]))
    note = API + "/notes/" + existing["note_id"]
    original = data(client.get(note))
    result = data(client.post(API + "/captures", json=payload))
    assert result["block_id"] == existing["block_id"] and result["projection_state"] == "attached"
    assert data(client.get(note)) == original


def test_day_timeline_and_inline_origins_share_the_joined_entry(client, db, sql_calls):
    from sqlalchemy import update
    from app.modules.captures.schema import capture_entries

    configure(client, inline_todos_enabled=True)
    lib = scope(client)
    payload = command(lib, body="- [ ] 记录")
    attached = data(client.post(API + "/captures", json=payload))
    pending = data(client.post(API + "/captures", json=dict(command(lib), timeline_only=True)))
    day = "/day-records/" + payload["day_key"]
    by_note = "/day-records/by-note/" + attached["note_id"]
    for url in (day, by_note, "/captures", "/captures?manage=true", "/inline-todos?source_type=capture"):
        sql_calls.clear()
        rows = data(client.get(API + url))["items"]
        if url.startswith("/inline-todos"):
            rows = [r["origin"] for r in rows]
        items = {r["id"]: r for r in rows}
        assert len(items) == len(rows)
        item = items[attached["id"]]
        assert item["projection_state"] == "attached" and item["edit_token"] == attached["edit_token"]
        if url.startswith("/captures"):
            assert items[pending["id"]]["projection_state"] == "pending"
        else:
            assert pending["id"] not in items
        assert not any("FROM capture_entries" in q for q in sql_calls)
    with db.engine.begin() as conn:
        conn.execute(update(capture_entries).where(
            capture_entries.c.capture_id == attached["id"]
        ).values(library_id=uid()))
    assert not data(client.get(API + day))["items"]
    rows = data(client.get(API + "/captures"))["items"]
    assert len(rows) == 2 and all(r["block_id"] is None for r in rows)


def test_batched_diary_reads_only_once_per_day_and_refreshes_after_writes(client, sql_calls, monkeypatch):
    from itertools import batched
    from app.modules.captures import queries

    lib = scope(client)
    commands = [command(lib, age) for age in (1, 1, 1, 1, 1, 2, 2)]
    url = API + "/captures"
    for payload in commands:
        data(client.post(url, json=payload))
    day = API + "/day-records/" + commands[0]["day_key"]
    before = {path: data(client.get(path)) for path in (day, url)}
    assert [len(before[path]["items"]) for path in (day, url)] == [5, 7]

    monkeypatch.setattr(queries, "batched", lambda rows, size: batched(rows, 2))
    for path, reads in ((day, 1), (url, 2)):
        sql_calls.clear()
        assert data(client.get(path)) == before[path]
        assert sum("notes.markdown" in q for q in sql_calls) == reads
    assert recycle(client, "note", before[day]["note_id"], before[day]["revision"]).is_success
    assert [row["projection_state"] for row in data(client.get(url))["items"]] == [
        *(["trashed"] * 5), "attached", "attached",
    ]


def test_day_and_by_note_lookups_load_the_bound_diary_body_once(client, sql_calls):
    cmd = command(scope(client))
    row = data(client.post(API + "/captures", json=cmd))
    for key in (cmd["day_key"], "by-note/" + row["note_id"]):
        sql_calls.clear()
        diary = data(client.get(API + "/day-records/" + key))
        assert diary["note_id"] == row["note_id"]
        assert diary["items"][0]["projection_state"] == "attached"
        assert sum("notes.markdown" in q for q in sql_calls) == 1


def test_day_projection_starts_with_the_binding_and_hides_unavailable_notes(client, sql_calls):
    from sqlalchemy import select, update
    from app.modules.captures import diary
    from app.modules.captures.schema import captures, period_bindings
    from app.modules.catalog.schema import folders
    from app.modules.notes.schema import notes

    lib = scope(client)
    cmd = command(lib)
    nid = data(client.post(API + "/captures", json=cmd))["note_id"]
    with client.app.state.db.engine.connect() as conn:
        source = conn.execute(select(captures).where(captures.c.capture_id == cmd["capture_id"])).mappings().one()
        folder = conn.scalar(select(notes.c.folder_id).where(notes.c.id == nid))

        def project():
            return diary.projections(conn, lib["library_id"], [source])[source["capture_id"]]

        sql_calls.clear()
        assert project()["note_id"] == nid
        reads = [q for q in sql_calls if "notes.markdown" in q]
        hidden = dict(projection_state="trashed", note_id=None, block_id=None, note_revision=None)
        for change in (
            update(period_bindings).where(period_bindings.c.note_id == nid).values(note_id=uid()),
            update(notes).where(notes.c.id == nid).values(library_id=uid()),
            update(notes).where(notes.c.id == nid).values(folder_id=uid()),
            update(notes).where(notes.c.id == nid).values(state="trashed"),
            update(folders).where(folders.c.id == folder).values(state="trashed"),
            update(folders).where(folders.c.id == folder).values(library_id=uid()),
        ):
            conn.execute(change)
            assert project() == hidden
            conn.rollback()
            assert project()["projection_state"] == "attached"
        assert len(reads) == 1
        assert "FROM period_bindings LEFT OUTER JOIN notes " in reads[0]


def test_capture_timeline_distinguishes_broken_and_unavailable_days(client):
    origin = scope(client)
    url = API + "/captures"
    for age in range(1, 6):
        payload = command(origin, age, f"记录 {age}")
        row = data(client.post(url, json={**payload, "timeline_only": age == 5}))
        if age == 3:
            assert recycle(client, "note", row["note_id"], "2").is_success
        if age not in (1, 2):
            continue
        note_url = API + "/notes/" + row["note_id"]
        note = data(client.get(note_url))
        body = note["markdown"]
        if age == 1:
            body += "\n重复引用 #capture-" + row["block_id"]
        else:
            body = "```\n" + body + "\n```"
        data(client.put(note_url + "/content", json={
            **origin, "operation_id": uid(), "edit_token": note["edit_token"],
            "base_revision": note["revision"], "base_content_hash": note["content_hash"],
            "writer_id": uid(), "client_seq": "1", "save_kind": "auto",
            "title": note["title"], "markdown": body,
        }))
    items = data(client.get(url))["items"]
    assert [r["projection_state"] for r in items] == [
        "missing_entry", "missing_block", "trashed", "attached", "pending",
    ]
    assert items[0]["block_id"] and items[1]["block_id"] is None
    assert items[2]["note_id"] is items[4]["note_id"] is None
    assert items[3]["note_id"] and items[3]["block_id"]


def test_unrepresentable_capture_times_do_not_change_records_or_diaries(client):
    url = API + "/captures"
    origin = scope(client)
    saved = command(origin)
    data(client.post(url, json=saved))
    before = data(client.get(url))
    row = before["items"][0]
    path = url + "/" + row["id"]
    diary = API + "/day-records/" + saved["day_key"]
    original = data(client.get(diary))
    for stamp in ("0001-01-01T00:01:00+08:00", "9999-12-31T23:59:59-01:00", "9999-12-31T23:59:59Z"):
        create = dict(command(origin), captured_at=stamp, day_key=stamp[:10])
        for result in (
            client.post(url, json=create),
            client.post(path + "/time-preview", json=dict(expected(row), captured_at=stamp)),
            client.patch(path, json=dict(expected(row), captured_at=stamp)),
        ):
            assert result.status_code == 409
            assert result.json()["error"]["code"] == "CAPTURE_TIME_UNVERIFIED"
        assert data(client.get(url)) == before
        assert data(client.get(diary)) == original


def test_capture_windows_and_untrusted_zone(client):
    url = API + "/captures"
    origin = scope(client)
    payload = command(origin)
    at = datetime.fromisoformat(payload["captured_at"]).astimezone(UTC)
    wrong = {**payload, "timezone": "UTC", "day_key": str(at.date())}
    assert client.post(url, json=wrong).status_code == 409
    assert client.post(url, json={**payload, "captured_at": str(at.replace(tzinfo=None))}).status_code == 422
    for age in [29, 30, 59, 60]:
        data(client.post(url, json=command(origin, age, str(age + 1))))
    first = data(client.get(url, params={"limit": 60}))
    assert [x["markdown"] for x in first["items"]] == ["30"]
    second = data(client.get(url, params={"limit": 60, "before": first["next_before"]}))
    assert [x["markdown"] for x in second["items"]] == ["31", "60"]
    assert not second["next_before"]
    assert len(data(client.get(url, params={"manage": True}))["items"]) == 4


def test_capture_workflows_and_current_readability(client):
    url = API + "/captures"
    configure(client, period_enabled=False)
    pending = command(scope(client))
    result = data(client.post(url, json=pending))
    assert result["note_id"] is None
    configure(client, period_enabled=True)
    path = API + "/day-records/" + result["day_key"]
    assert data(client.get(path))["note_id"] is None
    row = data(client.get(url))["items"][0]
    base = url + "/" + row["id"]
    cmd = expected(row)
    for _ in range(2):
        assert data(client.post(base + "/attach-day", json=cmd))["projection_state"] == "attached"
    note_id = data(client.get(path))["note_id"]
    assert len(data(client.get(path))["items"]) == 1
    stale = command(scope(client))
    configure(client, capture_enabled=False)
    assert data(client.get(path))["items"][0]["id"] == row["id"]
    assert client.get(url).status_code == 403
    assert client.post(url, json=command(scope(client))).status_code == 403
    configure(client, period_enabled=False)
    note = data(client.get(API + "/day-records/by-note/" + note_id))
    assert note["items"][0]["markdown"] == row["markdown"]
    configure(client, capture_enabled=True, period_enabled=True)
    assert client.post(url, json=stale).status_code == 403
    item = data(client.get(url))["items"][0]
    data(client.post(base + "/trash", json=expected(item)))
    operation = API + "/operations/" + pending["operation_id"]
    assert client.get(operation, params={"library_epoch": pending["library_epoch"]}).status_code == 404
    assert client.post(url, json=pending).status_code == 404
    trashed = data(client.get(url + "?trash=true"))["items"][0]
    data(client.post(base + "/restore", json=expected(trashed)))
    assert data(client.post(url, json=pending)) == result


def test_original_zone_used_after_switch(client):
    payload = command(scope(client))
    at = datetime.fromisoformat(payload["captured_at"]).replace(hour=1)
    payload["captured_at"] = at.isoformat()
    configure(client, timezone="America/Los_Angeles")
    changed = {**payload, "timezone": "America/Los_Angeles", "day_key": str(at.astimezone(UTC).date())}
    assert client.post(API + "/captures", json=changed).status_code == 409
    assert data(client.post(API + "/captures", json=payload))["day_key"] == payload["day_key"]


def test_capture_image_only(client, db):
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image
    from sqlalchemy import select
    from app.infrastructure.schema import jobs
    from app.modules.assets.schema import refs
    from app.modules.notes.schema import notes

    out = BytesIO()
    Image.new("RGB", (8, 8), "blue").save(out, "PNG")
    body = out.getvalue()
    origin = scope(client)
    payload = command(origin, body="")
    owner = {**origin, "capture_id": payload["capture_id"]}
    upload = data(client.post(API + "/uploads", json={
        **owner, "operation_id": uid(), "file_name": "image.png", "category": "image",
        "declared_mime": "image/png", "expected_bytes": len(body)}))
    url = API + "/uploads/" + upload["upload_id"]
    data(client.put(url + "/body", content=body, headers={
        "content-type": "application/octet-stream", "x-library-epoch": origin["library_epoch"]}))
    assert data(client.get(url, params=owner))["sha256"] == sha256(body).hexdigest()
    aid = data(client.post(url + "/complete", json={**origin, "operation_id": uid()}))["asset_id"]
    download = API + "/assets/" + aid + "/download"
    assert client.get(download).status_code == 404
    payload["asset_ids"] = [aid]
    result = data(client.post(API + "/captures", json=payload))
    assert data(client.post(API + "/captures", json=payload)) == result
    assert client.get(download).content == body
    with db.engine.connect() as conn:
        assert conn.scalars(select(refs.c.ref_kind).where(refs.c.asset_id == aid)).all() == ["capture"]
        assert conn.scalars(select(jobs.c.type).where(jobs.c.type == "thumbnail")).all() == ["thumbnail"]
        note = conn.execute(select(notes).where(notes.c.id == result["note_id"])).mappings().one()
        assert note["content_updated_at"] and not note["content_inferred"]


def test_time_preview_skips_target_body_but_rechecks_its_revision(client, sql_calls):
    origin = scope(client)
    source, dest = command(origin, 2), command(origin, 1)
    for payload in (source, dest):
        data(client.post(API + "/captures", json=payload))
    read_day = API + "/day-records/"
    before = data(client.get(read_day + source["day_key"]))
    item, = before["items"]
    url = API + "/captures/" + item["id"]
    for payload in (source, dest):
        target = data(client.get(read_day + payload["day_key"]))
        change = dict(expected(item), captured_at=payload["captured_at"])
        sql_calls.clear()
        preview = data(client.post(url + "/time-preview", json=change))
        assert (preview["target_id"], preview["target_revision"]) == (target["note_id"], target["revision"])
        assert sum("notes.markdown" in q for q in sql_calls) == 1
    data(client.post(API + "/captures", json=command(origin, 1, body="另一次编辑")))
    after = data(client.get(read_day + dest["day_key"]))
    assert after["revision"] != target["revision"]
    failed = client.patch(url, json=dict(change, preview_token=preview["preview_token"]))
    assert failed.status_code == 409 and failed.json()["error"]["code"] == "PREVIEW_CHANGED"
    assert data(client.get(read_day + source["day_key"])) == before
    assert data(client.get(read_day + dest["day_key"])) == after


def test_time_preview_moves_only_the_selected_capture_into_an_open_diary(client):
    origin = scope(client)
    source, target = command(origin, 2), command(origin, 1)
    first = data(client.post(API + "/captures", json=source))
    day_url = API + "/day-records/" + target["day_key"]
    diary = data(client.post(day_url + "/open", json={**origin, "operation_id": uid()}))
    entry = data(client.get(API + "/captures"))["items"][0]
    url = API + "/captures/" + entry["id"]
    change = dict(expected(entry), captured_at=target["captured_at"])
    review = data(client.post(url + "/time-preview", json=change))
    assert review["note_id"] == first["note_id"] and review["target_id"] == diary["note_id"]
    assert not data(client.get(day_url))["items"]
    data(client.patch(url, json={**change, "operation_id": uid(), "preview_token": review["preview_token"]}))
    assert [r["id"] for r in data(client.get(day_url))["items"]] == [entry["id"]]
    assert not data(client.get(API + "/day-records/" + source["day_key"]))["items"]
