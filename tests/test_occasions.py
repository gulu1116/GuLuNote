from datetime import date, datetime
from app.core.types import uid
from app.modules.occasions.routes import rules, Schedule
from app.modules.tasks.dates import Clock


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


def expected(row):
    return {
        **{
            k: row[k]
            for k in ("library_id", "library_epoch", "authorization_version", "edit_token")
        },
        "expected_revision": row["revision"],
        "operation_id": uid(),
    }


def test_occasion_page_and_reminders_use_current_task_state_and_individual_proofs(
    client, db, sql_calls, monkeypatch,
):
    from sqlalchemy import select, update

    from app.infrastructure.edit import proof
    from app.modules.occasions.schema import occasions
    from app.modules.reminders import routes
    from app.modules.tasks.schema import tasks
    from test_notes import post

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
        proofs = {
            r["id"]: proof(db, conn, lib, "occasion", r, [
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
    from test_notes import post
    from test_workspace import batch, preview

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
