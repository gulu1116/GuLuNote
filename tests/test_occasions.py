from datetime import date, datetime
from app.core.types import uid
from app.modules.occasions.dates import occurrence
from app.modules.occasions.routes import rules, Schedule
from app.modules.tasks.dates import Clock


def test_leap_preview_and_past_alert():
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
