from app.core.types import uid
from test_notes import post


def test_rename_preserves_body_links_and_checks_revision(client):
    note = post(client, "/notes", title="原名", markdown="原文必须保留").json()["data"]

    def rename(revision, title):
        return client.patch(
            f"/api/v1/notes/{note['id']}/metadata",
            json={
                "operation_id": uid(),
                "edit_token": note["edit_token"],
                "library_id": note["library_id"],
                "library_epoch": client.epoch,
                "expected_revision": revision,
                "title": title,
            },
        )

    assert rename("1", "新名").status_code == 200
    assert rename("1", "过期改名").status_code == 409
    actual = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    assert actual["title"] == "新名" and actual["markdown"] == "原文必须保留"
    assert client.get("/api/v1/search?q=新名").json()["data"]["items"][0]["note_id"] == note["id"]
