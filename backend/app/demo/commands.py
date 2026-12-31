"""Use the same revision proofs and preflights as the editor."""

from app.core.types import uid

API = "/api/v1"


def data(response):
    if not response.is_success:
        raise RuntimeError(
            f"{response.request.url.path} 返回 {response.status_code}，演示操作未完成"
        )
    return response.json()["data"]


def get(c, path):
    return data(c.get(path))


def bootstrap(c):
    return get(c, API + "/bootstrap")


def post(c, path, **values):
    return c.post(API + path, json=dict(operation_id=uid(), library_epoch=c.epoch) | values)


def put(c, path, **values):
    return c.put(API + path, json=dict(operation_id=uid(), library_epoch=c.epoch) | values)


def scope(c):
    boot = bootstrap(c)
    return {k: boot[k] for k in ("library_id", "library_epoch", "authorization_version")}


def origin(row):
    return dict(
        library_epoch=row["library_epoch"],
        library_id=row["library_id"],
        expected_revision=row["revision"],
        edit_token=row["edit_token"],
    )


def command(row, **values):
    return dict(operation_id=uid(), **origin(row), **values)


def expected(row):
    return command(row, authorization_version=row["authorization_version"])


def original(c, nid):
    return expected(get(c, API + "/notes/" + nid))


def edit(c, note, text, save_kind):
    path = "/notes/" + note["id"]
    row = get(c, API + path)
    data(
        put(
            c,
            path + "/content",
            writer_id=uid(),
            client_seq="1",
            base_revision=row["revision"],
            library_id=row["library_id"],
            edit_token=row["edit_token"],
            base_content_hash=row["content_hash"],
            save_kind=save_kind,
            title=row["title"],
            markdown=text,
        )
    )


def recycle(c, kind, id, revision):
    preview = data(post(c, "/recycle-previews", target_type=kind, target_id=id))
    return post(
        c,
        f"/{kind}s/{id}/trash",
        expected_revision=revision,
        preview_token=preview["preview_token"],
    )


def send(c, action, **values):
    proof = get(c, API + "/projects")["proof"]
    return data(post(c, "/projects", **expected(proof), action=action, **values))


def prepare(c, row):
    body = dict(
        **expected(row), source_type="capture", source_id=row["id"], target_type="task", fields={}
    )
    preview = data(post(c, "/conversions/preview", **body))
    return dict(body, operation_id=uid(), preview_token=preview["preview_token"])


def configure(c, **changes):
    settings = get(c, API + "/settings")
    body = dict(
        operation_id=uid(),
        **scope(c),
        expected_revision=bootstrap(c)["capabilities"]["feature_state"]["revision"],
        changes=[
            dict(key=k, value=v, expected_revision=settings[k]["revision"])
            for k, v in changes.items()
        ],
    )
    review = data(post(c, "/settings/preview", **body))
    data(
        post(
            c,
            "/settings/batch",
            **body,
            **{key: review[key] for key in ("expires", "edit_token", "confirmed")},
        )
    )


def complete(c, id, body):
    path = f"/uploads/{id}"
    reply = c.put(
        API + path + "/body",
        content=body,
        headers={"content-type": "application/octet-stream", "x-library-epoch": c.epoch},
    )
    reply.raise_for_status()
    return data(post(c, path + "/complete"))["asset_id"]


def upload(c, nid, body, name):
    session = data(
        post(
            c,
            "/uploads",
            note_id=nid,
            category="attachment",
            file_name=name,
            expected_bytes=len(body),
        )
    )
    return complete(c, session["upload_id"], body)


def ask(c, path, **fields):
    body = dict(operation_id=uid(), **scope(c), expected_provider_revision="1", **fields)
    proof = data(post(c, "/ai/scope-preview", **body))
    return data(post(c, path, **body, expires=proof["expires"], confirmation=proof["confirmation"]))


def drain(db, limit):
    from app.worker.main import run_once

    for _ in range(limit):
        if not run_once(db):
            return
    raise RuntimeError("演示任务未结束")
