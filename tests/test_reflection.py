from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app.core.types import uid, digest
from app.modules.reflection.periods import block_text, locate, span


def test_summary_anchors_are_content_checked():
    text = block_text([("完成", uid(), "正文\n[插入](note:foo)")])
    block = digest(text)
    assert locate("上文\n" + text + "\n手写", block)[0] == "intact"
    assert locate(text + "\n" + text, block)[0] == "edited"
    assert locate(text.replace("正文", "手写"), block)[0] == "edited"
    assert locate("手写", block)[0] == "missing"
    assert span("quarter", date(2026, 12, 17)) == (date(2026, 10, 1), date(2027, 1, 1), "2026-Q4")


def test_one_iso_week_and_protected_updates(client):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    scope = {k: boot[k] for k in ("library_id", "library_epoch", "authorization_version")}
    url = "/api/v1/periods/week/2027-01-01"
    other = "/api/v1/periods/week/2026-12-28"
    assert client.get(url).json()["data"]["label"] == "2026-W53"

    def create(path):
        return client.post(path, json=dict(**scope, operation_id=uid(), action="blank")).json()[
            "data"
        ]

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(create, [url, other])
    assert a == b and a["note_id"]
    info = client.get(url).json()["data"]
    assert info["state"] == "missing"
    cmd = dict(
        **scope,
        operation_id=uid(),
        action="refresh",
        edit_token=info["edit_token"],
        expected_revision=info["revision"],
    )
    assert client.post(url, json=cmd).status_code == 409
    cmd.update(action="insert", operation_id=uid())
    assert client.post(url, json=cmd).json()["data"] == a
    assert client.post(url, json=cmd).headers["X-Operation-Replayed"] == "true"
    assert client.get(url).json()["data"]["state"] == "current"
    cmd.update(action="unbind", operation_id=uid())
    assert client.post(url, json=cmd).status_code == 409
