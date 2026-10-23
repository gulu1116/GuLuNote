from app.core.types import uid
from app.modules.notes.document_parser import parse
from test_notes import post


def test_upload_hash_replay_and_history(client):
    c = client
    nid = post(c, "/notes").json()["data"]["id"]
    u = post(
        c,
        "/uploads",
        note_id=nid,
        category="image",
        file_name="odd.img",
        declared_mime="image/unknown",
        expected_bytes=7,
    ).json()["data"]["upload_id"]
    body = c.put(
        "/api/v1/uploads/" + u + "/body",
        content=b"picture",
        headers={"content-type": "application/octet-stream", "x-library-epoch": c.epoch},
    )
    assert body.status_code == 200
    aid = post(c, f"/uploads/{u}/complete").json()["data"]["asset_id"]
    assert post(c, f"/uploads/{u}/complete").json()["data"]["asset_id"] == aid
    assert c.get(f"/api/v1/assets/{aid}/download").content == b"picture"
    writer = uid()

    def save(seq, body):
        return c.put(
            f"/api/v1/notes/{nid}/content",
            json=dict(
                operation_id=uid(),
                library_epoch=c.epoch,
                writer_id=writer,
                client_seq=str(seq),
                base_revision="1",
                save_kind="manual",
                title="测试",
                markdown=body,
            ),
        )

    assert save(1, f"![图](asset:{aid})").status_code == 200
    assert save(2, "removed").status_code == 200
    assert c.get(f"/api/v1/assets/{aid}/download").content == b"picture"
    assert (
        post(
            c,
            "/uploads",
            note_id=nid,
            category="attachment",
            file_name="big",
            expected_bytes=5242881,
        ).status_code
        == 413
    )
    other = post(c, "/notes", markdown=f"![other](asset:{aid})")
    assert other.status_code == 422


def test_parser_excludes_code():
    id = uid()
    assert parse(f"```md\n![fake](asset:{id})\n```")[1] == set()
    assert parse(f"![real](asset:{id})")[1] == {id}
