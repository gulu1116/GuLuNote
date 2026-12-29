"""Exercise habit journals and writing statistics."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.types import uid
from app.infrastructure.uow import locked_tx
from app.modules.features import store
from api_client import API, data, get

F = "/api/v1/focus"
H = "/api/v1/habits"


def post(client, path, expected=200, **fields):
    res = client.post(path, json=dict(operation_id=uid(), library_epoch=client.epoch, **fields))
    assert res.status_code == expected, res.text
    return res.json().get("data")


def goal(client):
    return get(client, H)["targets"][0]


def change(client, action, expected=200, **data):
    row = goal(client)
    return post(client, H, expected, action=action, id=row["id"], revision=row["revision"], **data)


def history(db, enabled):
    with db.engine.begin() as c:
        tx = locked_tx(db, c)
        store(tx, dict(word_history_enabled=enabled, activity_history_enabled=enabled))


def stats(c):
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return data(c.get(API + f"/reports/time?start={day}&end={day}"))["time"]
