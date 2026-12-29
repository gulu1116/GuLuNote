"""Trash and restore using the current preview, group and authorization."""

from api_client import bootstrap, get, post


def recycle(client, kind, id, revision):
    token = post(client, "/recycle-previews", target_type=kind, target_id=id).json()["data"]
    return post(client, f"/{kind}s/{id}/trash", expected_revision=revision,
                preview_token=token["preview_token"])


def read_restore(client, kind, group_id, revision):
    boot = bootstrap(client)
    groups = get(client, "/api/v1/trash")["items"]
    item = next(g for g in groups if g["kind"] == kind and g["id"] == group_id)
    assert item["revision"] == revision
    assert item["library_id"] == boot["library_id"]
    assert item["library_epoch"] == boot["library_epoch"] == client.epoch
    return dict(library_id=item["library_id"], library_epoch=item["library_epoch"],
                authorization_version=boot["authorization_version"], expected_revision=revision)


def restore_group(client, kind, group_id, revision, **options):
    scope = read_restore(client, kind, group_id, revision)
    return post(client, f"/trash/{kind}/{group_id}/restore", **scope, **options)
