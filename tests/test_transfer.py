import zipfile
import pytest
from sqlalchemy import select
from app.core.errors import Problem
from app.infrastructure.db import Database
from app.modules.notes.schema import notes
from app.modules.transfer.archive import unpack, verify
from app.supervisor.backup import backup
from app.worker.main import run_once
from api_client import command, post
from trash_commands import recycle
from asset_commands import upload


def test_archive_paths(tmp_path):
    p = tmp_path / "bad.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("../escape", "bad")
    with pytest.raises(Problem):
        unpack(p)


def test_export_and_backup_restore(restore_copy, client, db, tmp_path):
    c = client
    n = post(c, "/notes", title="恢复验收", markdown="原样\r\n  保留").json()["data"]["id"]
    e = post(c, "/exports", kind="note_markdown", target_ids=[n]).json()["data"]
    assert run_once(db)
    content = c.get("/api/v1/transfers/" + e["transfer_id"] + "/download")
    assert content.status_code == 200
    p = tmp_path / "export.zip"
    p.write_bytes(content.content)
    m = verify(unpack(p), "gulunote-export")
    assert m["notes"][0]["source_id"] == n
    target = tmp_path / "backup.zip"
    backup(db, target)
    old = c.epoch
    try:
        result = restore_copy(target)
        assert result["epoch"] != old
        fresh = Database(db.config)
        with fresh.engine.connect() as conn:
            row = conn.execute(select(notes).where(notes.c.id == n)).mappings().one()
            assert row["markdown"] == "原样\r\n  保留"
        fresh.engine.dispose()
    finally:
        db.gate.active.unlink(missing_ok=True)


@pytest.mark.parametrize("broken", [{}, None, [], [{"title": "missing ID"}], [{"id": None}]])
@pytest.mark.parametrize("view, problem", [("render", (404, "NOT_FOUND")), ("download", (409, "TRANSFER_NOT_READY"))])
def test_incomplete_transfer_note_list_cannot_be_used(client, db, view, problem, broken):
    from sqlalchemy import update
    from app.modules.transfer.schema import transfers

    nid = post(client, "/notes", markdown="当前笔记").json()["data"]["id"]
    kind = "note_pdf" if view == "render" else "note_markdown"
    tid = post(client, "/exports", kind=kind, target_ids=[nid]).json()["data"]["transfer_id"]
    if view == "download":
        assert run_once(db)
    path = f"/api/v1/transfers/{tid}/{view}"
    assert client.get(path).is_success
    with db.engine.begin() as conn:
        query = select(transfers.c.payload_json).where(transfers.c.id == tid)
        data = conn.scalar(query)
        data["notes"] = data["notes"] + broken if broken and isinstance(broken, list) else broken
        conn.execute(update(transfers).where(transfers.c.id == tid).values(payload_json=data))
    response = client.get(path)
    if broken == [{"id": None}]:  # An explicit ID still goes through the normal note lookup.
        problem = (404, "NOT_FOUND")
    assert response.status_code == problem[0]
    assert response.json()["error"]["code"] == problem[1]
    assert client.get(f"/api/v1/notes/{nid}").json()["data"]["markdown"] == "当前笔记"


def test_missing_export_output_has_the_same_response_as_a_pending_transfer(client, db):
    note = post(client, "/notes", markdown="保留原笔记").json()["data"]
    task = post(client, "/exports", kind="note_markdown", target_ids=[note["id"]]).json()["data"]
    tid = task["transfer_id"]
    url = f"/api/v1/transfers/{tid}/download"
    pending = client.get(url)
    assert pending.status_code == 409 and pending.json()["error"]["code"] == "TRANSFER_NOT_READY"
    assert run_once(db)
    whole = client.get(url)
    part = client.get(url, headers={"Range": "bytes=1-7"})
    assert whole.status_code == 200 and part.status_code == 206
    assert part.content == whole.content[1:8] and part.headers["etag"] == whole.headers["etag"]
    target = db.config.root / "exports" / (tid + ".zip")
    target.unlink()
    for as_directory in (False, True):
        if as_directory:
            target.mkdir()
        try:
            missing = client.get(url)
            assert missing.status_code == 409 and missing.json()["error"] == pending.json()["error"]
        finally:
            if as_directory:
                target.rmdir()
    assert client.get(f"/api/v1/notes/{note['id']}").json()["data"]["markdown"] == "保留原笔记"


def test_portable_roundtrip(client, db, tmp_path):
    import base64

    c = client
    n = post(c, "/notes", title="导出回导", markdown="原始正文").json()["data"]["id"]
    e = post(c, "/exports", kind="note_markdown", target_ids=[n]).json()["data"]
    assert run_once(db)
    blob = c.get("/api/v1/transfers/" + e["transfer_id"] + "/download").content
    p = post(c, "/imports/prepare", archive_base64=base64.b64encode(blob).decode()).json()["data"]
    result = post(
        c, "/imports/" + p["transfer_id"] + "/commit", preview_token=p["preview_token"]
    ).json()["data"]
    assert len(result["imported"]) == 1 and result["imported"][0] != n
    assert c.get("/api/v1/notes/" + result["imported"][0]).json()["data"]["markdown"] == "原始正文"
    unavailable = c.get("/api/v1/transfers/" + p["transfer_id"] + "/download")
    assert unavailable.status_code == 409 and unavailable.json()["error"]["code"] == "TRANSFER_NOT_READY"


def test_archive_roundtrip_preserves_literal_targets_and_relinks_references(client, db, tmp_path):
    import base64

    target = post(client, "/notes", title="B", markdown="目标").json()["data"]["id"]
    old = f"note:{target}"
    path = f"B__{target[:8]}.md"

    def body(url):
        return (f'字面]({old}) [正文]({url} "标题 [旧]({old})")\r\n'
                f'示例]({path}) [引用][ref] `[示例]({path})`\r\n\r\n'
                f'> [ref]: <{url}> "示例 [文]({path})"\r\n')

    source = post(client, "/notes", title="A", markdown=body(old)).json()["data"]["id"]
    export = post(client, "/exports", kind="note_markdown", target_ids=[source, target]).json()["data"]
    assert run_once(db)
    archive = client.get(f"/api/v1/transfers/{export['transfer_id']}/download").content
    bundle = tmp_path / "notes.zip"
    bundle.write_bytes(archive)
    files = unpack(bundle)
    entries = verify(files, "gulunote-export")["notes"]
    assert files[f"notes/A__{source[:8]}.md"] == body(path).encode()
    plan = post(client, "/imports/prepare", archive_base64=base64.b64encode(archive).decode()).json()["data"]
    result = post(client, f"/imports/{plan['transfer_id']}/commit", preview_token=plan["preview_token"])
    imported = result.json()["data"]["imported"]
    ids = {entry["source_id"]: new for entry, new in zip(entries, imported, strict=True)}
    with db.engine.connect() as conn:
        rows = dict(conn.execute(select(notes.c.id, notes.c.markdown)).all())
    assert rows[source] == body(old)
    assert rows[ids[source]] == body("note:" + ids[target])
    assert rows[target] == rows[ids[target]] == "目标"


@pytest.mark.parametrize("literal", [
    '记录](asset:a)',
    r"\[字面](asset:a)",
    '<span title="](asset:a)">备注</span>',
    '[第二篇](b "提示 [示例](asset:a)")',
    '[当前](示例 "多行\r\n[代码](asset:a)")',
    '[说明][ref]',
])
def test_only_real_destinations_change_within_the_same_block(literal):
    from app.modules.transfer.links import rewrite

    def body(target):
        return (f'{literal} [![图](<{target}>)]({target} "示例 [图](asset:a)")\r\n'
                f'\r\n[ref]: {target} "只读 [图](asset:a)"\r\n')

    assert rewrite(body("asset:a"), {"asset:a": "img/picture.png"}) == body("img/picture.png")


def test_rewrite_resolves_multiline_and_encoded_destinations_by_raw_offsets():
    from app.modules.transfer.links import rewrite

    source = (
        "> [图](\r\n>   <asset&#58;a> '说明')\r\n\r\n"
        "- 🌠 [相对](<相对 路径.md>)\r\n"
        "- ![图](asset\\:a)\r\n\r\n"
        "行内\u2028标记 [引用](asset:a)\r\n"
    )
    assert rewrite(source, {"asset:a": "new", "%E7%9B%B8%E5%AF%B9%20%E8%B7%AF%E5%BE%84.md": "note:b"}) == (
        "> [图](\r\n>   <new> '说明')\r\n\r\n"
        "- 🌠 [相对](<note:b>)\r\n"
        "- ![图](new)\r\n\r\n"
        "行内\u2028标记 [引用](new)\r\n"
    )


def test_rewrite_allows_leading_whitespace_lines_trimmed_by_commonmark():
    from app.modules.transfer.links import rewrite

    source = "> \f\r\n> \u3000\r\n> [标题](a)\r\n> ![图](a)\r\n"
    assert rewrite(source, {"a": "asset:b"}) == source.replace("(a)", "(asset:b)")


def test_rewrite_matches_block_start_before_repeated_target_on_next_line():
    from app.modules.transfer.links import rewrite

    source = "> \f\r\n> `[示例](a)` [正文](\r\n>   a)\r\n"
    assert rewrite(source, {"a": "asset:b"}) == source.replace("  a)", "  asset:b)")


def test_rewrite_uses_the_first_reference_definition_even_in_blockquotes_and_lists():
    from app.modules.transfer.links import rewrite

    source = (
        "[文档][A] [图][B]\r\n\r\n"
        "> [a]:\r\n>   <entry.md> 'entry.md'\r\n\r\n"
        "- [b]: pic.png\r\n\r\n"
        "[A]: ignored.md\r\n"
    )
    assert rewrite(source, {"entry.md": "note:a", "pic.png": "asset:b", "ignored.md": "unused"}) == (
        "[文档][A] [图][B]\r\n\r\n"
        "> [a]:\r\n>   <note:a> 'entry.md'\r\n\r\n"
        "- [b]: asset:b\r\n\r\n"
        "[A]: ignored.md\r\n"
    )


def test_rewrite_preserves_literal_code():
    from app.modules.transfer.links import rewrite

    source = "[图](asset:abc)\r\n`[图](asset:abc)`\r\n\r\n```md\r\n[图](asset:abc)\r\n```\r\n"
    result = rewrite(source, {"asset:abc": "../assets/file.png"})
    assert result == source.replace("[图](asset:abc)", "[图](../assets/file.png)", 1)


def test_rewrite_distinguishes_backtick_runs_titles_and_empty_destinations():
    from app.modules.transfer.links import rewrite

    link = "[图](asset:a)"
    literal = "``前 " + link + " `\r\n" + link + " 后``"
    source = literal + " " + link + " [空]()\r\n\r\n![空]()\r\n[图2](<asset:a> '标题')\r\n"
    expected = literal + " [图](images/a.png) [空]()\r\n\r\n![空](zero)\r\n[图2](<images/a.png> '标题')\r\n"
    assert rewrite(source, {"asset:a": "images/a.png", "": "zero"}) == expected


def test_restore_rebuilds_thumbnail_cache_missing_on_a_new_machine(restore_copy, client, db, tmp_path):
    import io
    from PIL import Image
    from app.modules.assets.schema import assets

    nid = post(client, "/notes", title="跨系统图片恢复").json()["data"]["id"]
    output = io.BytesIO()
    Image.new("RGB", (80, 60), "#265b42").save(output, "PNG")
    content = output.getvalue()
    upload = post(client, "/uploads", note_id=nid, category="image", file_name="source.png",
                  declared_mime="image/png", expected_bytes=len(content)).json()["data"]["upload_id"]
    response = client.put(f"/api/v1/uploads/{upload}/body", content=content,
                          headers={"content-type": "application/octet-stream", "x-library-epoch": client.epoch})
    assert response.status_code == 200
    aid = post(client, f"/uploads/{upload}/complete").json()["data"]["asset_id"]
    assert run_once(db)
    thumbnail = db.config.root / "thumbnails" / f"{aid}.png"
    assert thumbnail.exists()
    archive = tmp_path / "portable-backup.zip"
    backup(db, archive)
    thumbnail.unlink()  # A fresh Windows/Linux target has no source-side cache.
    fresh = None
    try:
        restore_copy(archive)
        fresh = Database(db.config)
        with fresh.engine.connect() as connection:
            assert connection.scalar(select(assets.c.thumbnail_status).where(assets.c.id == aid)) == "pending"
        from app.worker.maintenance import collect
        collect(fresh)
        assert run_once(fresh)
        with fresh.engine.connect() as connection:
            assert connection.scalar(select(assets.c.thumbnail_status).where(assets.c.id == aid)) == "ready"
        assert thumbnail.read_bytes().startswith(b"\x89PNG")
    finally:
        if fresh:
            fresh.engine.dispose()
        db.gate.active.unlink(missing_ok=True)


def test_pdf_render_uses_the_export_snapshot(client):
    note = post(client, "/notes", title="导出前", markdown="保留这一版").json()["data"]
    job = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    path = "/api/v1/transfers/" + job["transfer_id"]
    assert client.get(path).json()["data"]["job_id"] == job["job_id"]
    assert client.patch("/api/v1/notes/" + note["id"] + "/metadata",
                        json=command(note, title="导出后")).is_success
    render = client.get(path + "/render").json()["data"]["notes"]
    assert len(render) == 1 and render[0]["id"] == note["id"] and render[0]["title"] == "导出前"


def test_transfer_read_guards_and_epoch(client, db, sql_calls):
    from sqlalchemy import update
    from app.core.types import uid
    from app.modules.transfer.schema import transfers

    def rejected(path, status, code):
        result = client.get(path)
        assert result.status_code == status and result.json()["error"]["code"] == code

    note = post(client, "/notes", markdown="导出资料").json()["data"]
    archive = post(client, "/exports", kind="note_markdown", target_ids=[note["id"]]).json()["data"]
    url = "/api/v1/transfers/" + archive["transfer_id"]
    rejected(url + "/render", 404, "NOT_FOUND")
    rejected(url + "/download", 409, "TRANSFER_NOT_READY")
    assert run_once(db)
    sql_calls.clear()
    assert client.get(url + "/download").is_success
    reads = [sql.lower() for sql in sql_calls if "from transfer_requests" in sql.lower()]
    assert len(reads) == 1 and "json_extract" in reads[0] and "json_length" in reads[0]
    pdf = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    render = "/api/v1/transfers/" + pdf["transfer_id"] + "/render"
    assert recycle(client, "note", note["id"], note["revision"]).is_success
    rejected(render, 410, "NOTE_DELETED")
    rejected(url + "/download", 410, "NOTE_DELETED")
    assert client.get(url).json()["data"] == {
        "id": archive["transfer_id"], "job_id": archive["job_id"],
        "kind": "note_markdown", "state": "succeeded",
    }
    deleted = {"id": note["id"]}
    missing = {"id": uid()}
    for snapshots, status, code in (
        ([deleted, deleted, missing], 410, "NOTE_DELETED"),
        ([missing, deleted], 404, "NOT_FOUND"),
    ):
        with db.engine.begin() as conn:
            conn.execute(update(transfers).where(
                transfers.c.id == archive["transfer_id"]
            ).values(payload_json={"notes": snapshots}))
        rejected(url + "/download", status, code)
    with db.engine.begin() as conn:
        conn.execute(update(transfers).values(epoch=uid()))
    rejected(url, 404, "NOT_FOUND")
    rejected(render, 404, "NOT_FOUND")
    rejected(url + "/download", 409, "TRANSFER_NOT_READY")


@pytest.mark.parametrize("size", [0, 4096, 4097, 1024 * 1024 + 1])
def test_export_verifies_and_preserves_originals_at_buffer_boundaries(client, db, size):
    from app.modules.transfer import service
    from app.worker.queue import claim

    note = post(client, "/notes").json()["data"]
    body = (bytes(range(256)) * (size // 256 + 1))[:size]
    aid = upload(client, note["id"], body, "附件.txt")
    job = post(client, "/exports", kind="note_markdown", target_ids=[note["id"]]).json()["data"]
    service.export(db, claim(db))
    path = db.config.root / "exports" / (job["transfer_id"] + ".zip")
    members = unpack(path)
    verify(members, "gulunote-export")
    assert members[f"assets/{aid}/附件.txt"] == body


@pytest.mark.parametrize("change", ["corrupt", "replaced", "truncated", "extended", "missing"])
def test_modified_original_does_not_publish_or_overwrite_archive(tmp_path, monkeypatch, change):
    from types import SimpleNamespace

    from app.modules.transfer import service
    from app.modules.transfer.archive import sha

    src = tmp_path / "original"
    data = b"abc" * (256 * 1024)
    src.write_bytes(data)
    db = SimpleNamespace(asset_root=tmp_path)
    asset = dict(id="a", storage_key=src.name, original_name="原件", sha256=sha(data))
    target = tmp_path / "archive.zip"
    target.write_bytes(b"saved")
    pack = service.pack

    def interfere(*args, **kwargs):
        if change == "missing":
            src.unlink()
        elif change == "replaced":
            src.write_bytes(b"!" + data[1:])
        elif change == "truncated":
            src.write_bytes(data[:-1])
        elif change == "extended":
            src.write_bytes(data + b"!")
        pack(*args, **kwargs)

    if change == "corrupt":
        src.write_bytes(b"corrupt")
    monkeypatch.setattr(service, "pack", interfere)
    with pytest.raises(FileNotFoundError if change == "missing" else Problem) as failed:
        service.write_archive(db, target, {"notes": [], "include_assets": True}, [asset], "test")
    if change != "missing":
        assert (failed.value.code, failed.value.status) == ("FILE_CORRUPT", 422)
    assert target.read_bytes() == b"saved"
    assert not list(tmp_path.glob("archive.zip.*.tmp"))


def test_streaming_export_limits_count_manifest_and_check_originals_first(tmp_path, monkeypatch):
    from app.modules.transfer import archive

    content = bytes(range(256)) * 16
    path, out = tmp_path / "source", tmp_path / "out"
    path.write_bytes(content)
    out.write_bytes(b"previous")
    files = {"one.md": b"one"}
    original = ("one.dat", path, archive.sha(content))

    def reject(member, message):
        with pytest.raises(Problem, match=message):
            archive.pack(out, files, {"format": "test"}, originals=[member])
        assert out.read_bytes() == b"previous"
        assert not list(tmp_path.glob("*.tmp"))

    monkeypatch.setattr(archive, "MAX_BYTES", 1024)
    reject(original, "Package exceeds restore limits")
    reject(("one.dat", path, archive.sha(b"changed")), "附件完整性校验失败")
    monkeypatch.setattr(archive, "MAX_BYTES", len(content) + 3)
    reject(original, "Package exceeds restore limits")
    monkeypatch.setattr(archive, "MAX_BYTES", 8192)
    monkeypatch.setattr(archive, "MAX_MEMBERS", 2)
    reject(original, "Package exceeds restore limits")
    monkeypatch.setattr(archive, "MAX_MEMBERS", 3)
    archive.pack(out, files, {"format": "test"}, originals=[original])
    assert unpack(out)["one.dat"] == content


def test_pdf_worker_checks_original_before_rendering(client, db, monkeypatch):
    from app.modules.transfer import service
    from app.worker.queue import claim

    note = post(client, "/notes", markdown="渲染前核对原件").json()["data"]
    aid = upload(client, note["id"])
    job = post(client, "/exports", kind="note_pdf", target_ids=[note["id"]]).json()["data"]
    (db.asset_root / aid / "original").write_bytes(b"oops")
    monkeypatch.setattr(service, "render_pdf", lambda *args: pytest.fail("corrupt original"))
    with pytest.raises(Problem) as exc:
        service.export(db, claim(db))
    assert (exc.value.status, exc.value.code) == (422, "FILE_CORRUPT")
    assert client.get("/api/v1/transfers/" + job["transfer_id"] + "/download").status_code == 409
