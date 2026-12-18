from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.types import uid
from app.modules.captures.calendar import day_key


API = "/api/v1"


def data(response):
    assert response.status_code < 300, response.text
    return response.json()["data"]


def scope(client):
    boot = data(client.get(API + "/bootstrap"))
    return {k: boot[k] for k in ("library_id", "library_epoch", "authorization_version")}


def expected(item):
    return {"operation_id": uid(), "expected_revision": item["revision"],
            **{k: item[k] for k in ("library_id", "library_epoch", "authorization_version", "edit_token")}}


def command(origin, days=1, body="相同内容"):
    zone = "Asia/Shanghai"
    at = datetime.now(ZoneInfo(zone)).replace(hour=23, minute=59, second=0, microsecond=0)
    at -= timedelta(days=days)
    return dict(**origin, capture_id=uid(), operation_id=uid(), captured_at=at.isoformat(),
                timezone=zone, day_key=str(day_key(at, zone)), markdown=body)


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
