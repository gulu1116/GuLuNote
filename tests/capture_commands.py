"""Synthetic capture timestamps and library scope from a live bootstrap."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.types import uid
from app.modules.captures.calendar import day_key
from api_client import API, bootstrap, data, expected


def scope(client):
    boot = bootstrap(client)
    return {k: boot[k] for k in ("library_id", "library_epoch", "authorization_version")}


def command(origin, days=1, body="相同内容"):
    zone = "Asia/Shanghai"
    at = datetime.now(ZoneInfo(zone)).replace(hour=23, minute=59, second=0, microsecond=0)
    at -= timedelta(days=days)
    return dict(**origin, capture_id=uid(), operation_id=uid(), captured_at=at.isoformat(),
                timezone=zone, day_key=str(day_key(at, zone)), markdown=body)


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


def upload_image(client, origin, cid, color, *, note_id=None):
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image

    image = BytesIO()
    Image.new("RGB", (4, 4), color).save(image, "PNG")
    body = image.getvalue()
    owner = {**origin, "note_id": note_id} if note_id else {**origin, "capture_id": cid}
    operation = uid()
    upload = data(client.post(API + "/uploads", json={
        **owner, "operation_id": operation, "file_name": color + ".png", "category": "image",
        "declared_mime": "image/png", "expected_bytes": len(body)}))
    url = API + "/uploads/" + upload["upload_id"]
    data(client.put(url + "/body", content=body, headers={
        "content-type": "application/octet-stream", "x-library-epoch": origin["library_epoch"]}))
    result = data(client.post(url + "/complete", json={**origin, "operation_id": uid()}))
    cancel = {**owner, "operation_id": uid(), "upload_operation_id": operation,
              "asset_id": result["asset_id"], "sha256": sha256(body).hexdigest()}
    return url + "/cancel", cancel
