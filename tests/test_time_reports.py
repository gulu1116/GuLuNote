from datetime import datetime, UTC, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.infrastructure.schema import events
from app.infrastructure.uow import locked_tx
from app.modules.workspace_settings import store
from app.core.types import uid
from test_capture_records import command, data, expected, scope, API
from test_notes import post


def history(db, enabled):
    with db.engine.begin() as c:
        tx = locked_tx(db, c)
        for key in ("word_history_enabled", "activity_history_enabled"):
            store(tx, key, enabled)


def stats(c):
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return data(c.get(API + f"/reports/time?start={day}&end={day}"))["time"]


def test_capture_words_replay_trash_restore(client, db):
    history(db, True)
    body = command(scope(client), 0, "今天完成读书笔记")
    body["captured_at"] = datetime.now(UTC).isoformat()
    item = data(client.post(API + "/captures", json=body))
    assert data(client.post(API + "/captures", json=body)) == item
    path = API + "/captures/" + item["id"]
    assert sum(stats(client)["words"].values()) == 8
    trashed = data(client.post(path + "/trash", json=expected(item)))
    assert sum(stats(client)["words"].values()) == 0
    data(client.post(path + "/restore", json=expected(trashed)))
    assert sum(stats(client)["words"].values()) == 8


def test_active_minutes_and_privacy(client, db):
    def save(text, at):
        nid = data(post(client, "/notes", title="手写"))["id"]
        n = data(client.get(API + "/notes/" + nid))
        payload = dict(
            **scope(client),
            operation_id=uid(),
            writer_id=uid(),
            client_seq="1",
            save_kind="auto",
            title=n["title"],
            markdown=text,
            edit_token=n["edit_token"],
            base_revision=n["revision"],
            base_content_hash=n["content_hash"],
            edited_at=at.isoformat(),
        )
        for _ in range(2):
            data(client.put(API + "/notes/" + nid + "/content", json=payload))

    stamp = datetime.now(UTC).replace(second=0, microsecond=0)
    save("未授权", stamp)
    assert "words" not in stats(client)
    history(db, True)
    save("第一次", stamp)
    save("第二次", stamp)
    assert stats(client)["activity"]["minutes"] == 1
    assert sum(stats(client)["words"].values()) == 6
    history(db, False)
    save("关闭", stamp - timedelta(minutes=1))
    history(db, True)
    assert stats(client)["activity"]["minutes"] == 1
    with db.engine.connect() as c:
        records = list(c.scalars(select(events.c.delta).where(events.c.entity_type == "writing")))
        assert records == [{"active": True, "net": 3}] * 2
