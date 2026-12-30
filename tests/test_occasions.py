from datetime import date, datetime
from app.core.types import uid
from app.modules.occasions.routes import rules, Schedule
from app.modules.tasks.dates import Clock
from api_client import expected, post


def test_leap_preview_and_past_alert():
    from app.modules.occasions.dates import occurrence

    target = date(2024, 2, 29)
    today = date(2025, 2, 19)
    assert occurrence(target, "yearly", today) == date(2025, 2, 28)
    assert occurrence(target, "leap_only", today) == date(2028, 2, 29)
    zone = Clock("Asia/Shanghai", datetime(2026, 12, 16, 2))
    cmd = Schedule(
        operation_id=uid(),
        library_epoch=uid(),
        expected_revision="0",
        day=date(2026, 12, 19),
        offsets=[0, 1, 3, 3],
    )
    alerts, skipped = rules(cmd, zone)
    assert [r.minutes for r in alerts] == [0, -1440] and skipped == [3]


def test_occasion_page_and_reminders_use_current_task_state_and_individual_proofs(
    client, db, sql_calls, monkeypatch,
):
    from sqlalchemy import select, update

    from app.infrastructure.edit import proof_factory
    from app.modules.occasions.schema import occasions
    from app.modules.reminders import routes
    from app.modules.tasks.schema import tasks

    url = "/api/v1/occasions"
    day = "2032-02-29"
    stamp = datetime(2032, 2, 29, 1, 1)
    changes = {
        "active": {}, "done": {"completed_at": stamp}, "cancelled": {"cancelled_at": stamp},
        "trashed": {"trashed_at": stamp}, "promoted": {"promoted_project_id": uid()},
        "moved": {"start_date": date(2032, 3, 1)}, "due": {"due_date": date(2032, 3, 1)},
    }
    for title in changes:
        assert post(client, "/occasions", title=title, target_date=day).is_success
    tasks_by_title = {}
    for row in client.get(url).json()["data"]["items"]:
        created = client.post(url + "/" + row["id"] + "/schedule", json=dict(
            expected(row), day=day, offsets=[0],
        )).json()["data"]
        tasks_by_title[row["title"]] = created["task_id"]
    with db.engine.begin() as conn:
        lib = db.identity(conn)
        for title, fields in changes.items():
            conn.execute(update(tasks).where(tasks.c.id == tasks_by_title[title]).values(
                description="独立正文" * 200, **fields))
        raw = conn.execute(select(occasions)).mappings().all()
        sign = proof_factory(db, conn, lib)
        proofs = {
            r["id"]: sign("occasion", r, [
                r["title"], day, r["mode"], r["state"], r["pinned"], r["recurrence"], r["bindings"],
            ]) for r in raw
        }

    sql_calls.clear()
    data = client.get(url).json()["data"]
    listing = list(sql_calls)
    assert data["reminders"] and len(data["items"]) == len(proofs)
    for item in data["items"]:
        ident, title = item["id"], item["title"]
        assert proofs[ident].items() <= item.items()
        assert item["entries"] == [dict(
            id=tasks_by_title[title], day=day, trashed=title == "trashed",
            moved=title == "moved", can_sync=title == "active",
        )]

    sql_calls.clear()
    monkeypatch.setattr(routes, "now", lambda: stamp)
    due = client.get("/api/v1/reminders").json()["data"]["items"]
    assert {row["entity_id"] for row in due} == {tasks_by_title[t] for t in ["active", "moved", "due"]}
    assert all(row["missed"] for row in due)
    assert sum("library_heads.authorization_version" in q for q in listing) == 1
    for batch in (listing, sql_calls):
        assert sum("app_settings" in q for q in batch) == 1
        assert not any("tasks.description" in q or "projects.description" in q for q in batch)


def test_disabled_reminders_preserve_existing_bindings_and_reject_new_offsets(client):
    from settings_commands import batch, preview

    day = "2032-02-29"
    url = "/api/v1/occasions"
    for title in ("linked", "new"):
        assert post(client, "/occasions", title=title, target_date=day).is_success

    def schedule(title, offsets):
        data = client.get(url).json()["data"]
        row = next(item for item in data["items"] if item["title"] == title)
        return client.post(url + "/" + row["id"] + "/schedule", json=dict(
            expected(row), day=day, offsets=offsets,
        ))

    tid = schedule("linked", [0]).json()["data"]["task_id"]
    batch(client, preview(client, dict(reminders_enabled=False)))
    assert not client.get(url).json()["data"]["reminders"]
    assert schedule("linked", [0]).json()["data"] == {"existing": True, "task_id": tid}
    blocked = schedule("new", [0])
    assert blocked.status_code == 403 and blocked.json()["error"]["message"] == "Reminders disabled"
    assert [t["id"] for t in client.get("/api/v1/tasks").json()["data"]["items"]] == [tid]
    assert schedule("new", []).is_success


def test_one_schedule_per_day(client, db):
    c = client
    url = "/api/v1/occasions"
    form = dict(title="旅行", target_date="2032-02-29", recurrence="yearly")
    created = c.post(url, json=dict(form, operation_id=uid(), library_epoch=c.epoch))
    assert created.status_code == 200, created.text

    def read():
        return c.get(url).json()["data"]["items"][0]

    row = read()
    path = url + "/" + row["id"]
    first = dict(expected(row), day=row["day"], offsets=[0, 1, 3])
    result = c.post(path + "/schedule", json=first)
    assert result.status_code == 200, result.text
    tid = result.json()["data"]["task_id"]
    for values in (first, dict(expected(read()), day=row["day"])):
        assert c.post(path + "/schedule", json=values).json()["data"]["task_id"] == tid
    task_url = "/api/v1/tasks/" + tid
    task = c.get(task_url).json()["data"]
    assert task["start_at"] == "2032-02-29" and len(task["reminders"]) == 3
    # 用户在计划中移动了日程，不能用纪念日覆盖。
    updated = c.patch(task_url, json=dict(expected(task), fields={"start_at": "2032-03-02"}))
    assert updated.status_code == 200, updated.text
    update = {**expected(read()), **form, "target_date": "2032-03-01", "sync": True}
    assert c.patch(path, json=update).status_code == 409
    assert c.get(task_url).json()["data"]["start_at"] == "2032-03-02"
    assert read()["entries"][0]["moved"]


def test_handoff_reuses_the_locked_source_but_verifies_each_selected_line(client, db, sql_calls):
    from sqlalchemy import select
    from app.modules.captures.schema import conversions, inline_todos
    from app.modules.tasks.schema import tasks

    note = post(client, "/notes", markdown="- [ ] 重名\n- [ ] 跟进\n- [ ] 重名\n- [x] 已勾").json()["data"]
    path = "/api/v1/handoff/" + note["id"]
    offer = client.get(path).json()["data"]
    lines = offer["items"]
    choices = [{"key": item["key"], "title": f" 事项 {i} "} for i, item in enumerate(reversed(lines))]
    choices[0]["plan_date"] = "2027-01-18"
    confirm = dict(expected(offer["proof"]), choices=choices)
    second = inline_todos.c.line_id == choices[1]["key"]

    # The first row still looks current. A stale sibling must roll the first task back.
    with db.engine.begin() as c:
        c.execute(inline_todos.update().where(second).values(source_revision=0))
    stale = client.post(path, json=confirm)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
    with db.engine.begin() as c:
        assert not c.scalar(select(tasks.c.id)) and not c.scalar(select(conversions.c.id))
        c.execute(inline_todos.update().where(second).values(source_revision=1))

    sql_calls.clear()
    reply = client.post(path, json=confirm)
    assert reply.status_code == 200
    result = reply.json()["data"]
    assert [item["key"] for item in result["items"]] == [item["key"] for item in choices]
    assert sum("notes.markdown" in q for q in sql_calls) == 1
    assert sum("FROM inline_todos" in q for q in sql_calls) == 1
    assert client.post(path, json=confirm).json()["data"] == result
    assert client.get("/api/v1/notes/" + note["id"]).json()["data"] == note
    with db.engine.connect() as c:
        rows = {r.line_id: r for r in c.execute(select(conversions))}
    assert len(rows) == len({r.operation_id for r in rows.values()}) == len(choices)
    for i, (item, line) in enumerate(zip(result["items"], reversed(lines), strict=True)):
        row = rows[line["key"]]
        assert row.operation_id != confirm["operation_id"] and row.target_id == item["id"]
        assert row.block_id == line["block_id"] and not row.check_source and not row.checked_before
        task = client.get("/api/v1/tasks/" + item["id"]).json()["data"]
        assert task["description"] == line["quote"] and task["title"] == choices[i]["title"].strip()
        assert task["note_ids"] == [note["id"]] and task["plan_start"] == choices[i].get("plan_date")
    fresh = client.get(path).json()["data"]
    repeated = client.post(path, json=dict(expected(fresh["proof"]), choices=choices))
    assert repeated.json()["error"]["code"] == "ALREADY_CONVERTED"


def test_handoff_rechecks_referenced_attachment_and_rolls_back_prior_choice(client, db, monkeypatch):
    from sqlalchemy import select
    from app.modules.assets.schema import refs
    from app.modules.captures import conversion
    from app.modules.captures.schema import conversions
    from app.modules.tasks.schema import tasks
    from api_client import data
    from capture_commands import scope, upload_image

    note = data(post(client, "/notes", title="图文交接"))
    _, image = upload_image(client, scope(client), None, "blue", note_id=note["id"])
    aid = image["asset_id"]
    body = f"- [ ] 先记录\n- [ ] 再看图 ![原图][ref]\n\n[ref]: asset:{aid}"
    path = "/api/v1/notes/" + note["id"]
    data(client.put(path + "/content", json={
        **scope(client), "operation_id": uid(), "edit_token": note["edit_token"], "writer_id": uid(),
        "client_seq": "1", "base_revision": note["revision"], "base_content_hash": note["content_hash"],
        "title": note["title"], "markdown": body, "save_kind": "auto",
    }))
    url = "/api/v1/handoff/" + note["id"]
    offer = data(client.get(url))
    cmd = dict(expected(offer["proof"]), choices=[{"key": r["key"], "title": r["title"]} for r in offer["items"]])
    with monkeypatch.context() as patch:
        patch.setattr(conversion, "intact_original", lambda *args: False)
        failed = client.post(url, json=cmd)
    assert failed.status_code == 422 and failed.json()["error"]["code"] == "ASSET_NOT_READY"
    with db.engine.connect() as c:
        assert not c.scalar(select(tasks.c.id)) and not c.scalar(select(conversions.c.id))
    first, second = data(client.post(url, json=cmd))["items"]
    with db.engine.connect() as c:
        linked = c.execute(select(conversions.c.target_id, refs.c.asset_id).join(
            refs, refs.c.ref_owner_id == conversions.c.id).where(refs.c.ref_kind == "conversion")).all()
    assert linked == [(second["id"], aid)]
    assert data(client.get(path))["markdown"] == body
    assert data(client.get("/api/v1/tasks/" + first["id"]))["description"] == "先记录"
    assert data(client.get("/api/v1/tasks/" + second["id"]))["description"] == (
        f"再看图 ![原图][ref]\n\n[REF]: /api/v1/assets/{aid}/download"
    )


def test_handoff_limits_recent_results_before_verifying_every_source(client, db, sql_calls):
    from datetime import timedelta
    from sqlalchemy import select
    from app.modules.ai.schema import citations, requests
    from ai_commands import add_history, enable, send

    enable(client)
    source = post(client, "/notes", markdown="清点物资").json()["data"]
    nid = source["id"]
    path = "/api/v1/handoff/" + nid
    provider = post(client, "/providers", display_name="离线", kind="mock").json()["data"]
    scope = dict(kind="selected_notes", note_ids=[nid])
    send(client, "/ai/questions", scope=scope, question="计划", provider_id=provider["id"])
    with db.engine.begin() as conn:
        template = dict(conn.execute(select(requests)).mappings().one())
        rows, refs = [], []
        for i in range(9):
            item = dict(quote="不存在" if i == 2 else "清点物资", title=f"任务{i}")
            row = dict(template, id=uid(), state="completed", result_json=dict(action_items=[item]),
                       scope_json=dict(kind="all") if i == 4 else scope,
                       created_at=template["created_at"] + timedelta(seconds=i + 1))
            rows.append(row)
            first = dict(request_id=row["id"], evidence_id="E1", source_kind="note", note_id=nid,
                         source_revision=int(source["revision"]), content_hash=source["content_hash"],
                         title=source["title"], path_json=[], excerpt="清点物资", anchor="", state="active")
            extra = {3: dict(state="deleted"), 5: dict(source_revision=99),
                     6: dict(source_kind="task"), 7: dict(note_id=None)}.get(i, {})
            refs.extend((first, dict(first, evidence_id="E2", **extra)))
        add_history(conn, rows)
        conn.execute(citations.insert(), refs)

    sql_calls.clear()
    preview = client.get(path).json()["data"]
    assert [item["title"] for item in preview["items"]] == ["任务8", "任务1"]
    reads = [s for s in sql_calls if "FROM ai_citations" in s and "FROM ai_requests" not in s]
    assert len(reads) == 1 and "ai_citations.excerpt" not in reads[0]
    with db.engine.begin() as conn:
        conn.execute(citations.update().where(
            citations.c.request_id == rows[-1]["id"], citations.c.evidence_id == "E2"
        ).values(content_hash="0" * 64))
    proof = expected(preview["proof"])
    assert client.post(path + "/copy", json=proof).status_code == 409
    assert [r["title"] for r in client.get(path).json()["data"]["items"]] == ["任务1"]


def test_select_only_and_replay(client):
    c = client
    source = c.post(
        "/api/v1/notes",
        json=dict(
            operation_id=uid(),
            library_epoch=c.epoch,
            title="准备",
            markdown="- [ ] 校对\n- [ ] 提交\n- [ ] 通知\n\n```\n- [ ] 忽略\n```",
        ),
    ).json()["data"]
    path = "/api/v1/handoff/" + source["id"]
    preview = c.get(path).json()["data"]
    assert len(preview["items"]) == 3
    assert c.get("/api/v1/handoff?q=无结果").json()["data"]["items"] == []
    copy = c.post(path + "/copy", json=expected(preview["proof"]))
    assert copy.json()["data"] == {"markdown": source["markdown"]}
    selection = dict(
        expected(preview["proof"]),
        choices=[dict(title=x["title"], key=x["key"]) for x in preview["items"][:2]],
    )
    first = c.post(path, json=selection)
    assert first.status_code == 200, first.text
    assert c.post(path, json=selection).json()["data"] == first.json()["data"]
    tasks = c.get("/api/v1/tasks").json()["data"]["items"]
    assert sorted(x["title"] for x in tasks) == ["提交", "校对"]
    assert all(x["note_ids"] == [source["id"]] for x in tasks)
    old = c.get(path).json()["data"]
    note_url = "/api/v1/notes/" + source["id"]
    newer = c.put(
        note_url + "/content",
        json=dict(
            {k: v for k, v in expected(source).items() if k != "expected_revision"},
            writer_id=uid(),
            client_seq="1",
            base_revision=source["revision"],
            base_content_hash=source["content_hash"],
            save_kind="manual",
            title=source["title"],
            markdown=source["markdown"] + "\n后来修改",
        ),
    )
    assert newer.status_code == 200, newer.text
    rejected = c.post(
        path,
        json=dict(expected(old["proof"]), choices=[dict(title="通知", key=old["items"][2]["key"])]),
    )
    assert rejected.status_code == 409
    assert c.post(path + "/copy", json=expected(old["proof"])).status_code == 409


def test_edit_pin_and_archive_without_scheduling(client):
    url = "/api/v1/occasions"
    form = dict(title="纪念日", target_date="2032-02-29", recurrence="yearly")
    assert client.post(url, json=dict(form, operation_id=uid(), library_epoch=client.epoch)).is_success
    row = client.get(url).json()["data"]["items"][0]
    path = url + "/" + row["id"]
    changed = dict(form, title="新标题", pinned=True)
    assert client.patch(path, json={**expected(row), **changed}).is_success
    latest = client.get(url).json()["data"]["items"][0]
    assert latest["title"] == "新标题" and latest["pinned"] and not latest["entries"]
    assert client.patch(path, json={**expected(row), **form}).status_code == 409
    assert client.patch(path, json={**expected(latest), **changed, "state": "archived"}).is_success
    assert not client.get("/api/v1/tasks").json()["data"]["items"]
