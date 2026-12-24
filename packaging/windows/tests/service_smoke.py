"""Exercise real API/worker/files/rendering on an isolated installed knowledge base."""

import argparse
import hashlib
from http.cookiejar import CookieJar
import io
import json
from pathlib import Path
import time
import urllib.request
from urllib.error import HTTPError
from uuid import uuid4
import zipfile

from PIL import Image
from pypdf import PdfReader


def run(origin, evidence):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar()))
    csrf, epoch = "", ""

    def call(path, data=None, method=None, binary=None):
        body = json.dumps({"operation_id": str(uuid4()), "library_epoch": epoch, **data}, ensure_ascii=False).encode() if data is not None else binary
        headers = {"X-CSRF-Token": csrf, "Content-Type": "application/octet-stream" if binary is not None else "application/json", "X-Library-Epoch": epoch}
        request = urllib.request.Request(origin + "/api/v1" + path, data=body, method=method, headers=headers)
        with opener.open(request, timeout=20) as response:
            content = response.read()
            return json.loads(content)["data"] if response.headers.get("Content-Type", "").startswith("application/json") else content

    boot = call("/bootstrap")
    csrf, epoch = boot["csrf_token"], boot["library_epoch"]
    note = call("/notes", {"title": "Windows 安装验收", "markdown": "# 中文笔记\n\nWindows packaging test\n\n```mermaid\ngraph LR\nA-->B\n```\n\n公式：$a^2+b^2=c^2$"})
    note = call(f"/notes/{note['id']}")
    output = io.BytesIO()
    Image.new("RGB", (1200, 800), "#265b42").save(output, "PNG")
    image = output.getvalue()
    upload = call("/uploads", {"note_id": note["id"], "category": "image", "file_name": "验收图片.png", "declared_mime": "image/png", "expected_bytes": len(image)})
    call(f"/uploads/{upload['upload_id']}/body", method="PUT", binary=image)
    asset = call(f"/uploads/{upload['upload_id']}/complete", {})["asset_id"]
    call(f"/notes/{note['id']}/content", {"writer_id": str(uuid4()), "client_seq": "1", "library_id": boot["library_id"],
         "edit_token": note["edit_token"], "base_revision": note["revision"],
         "base_content_hash": note["content_hash"], "save_kind": "manual", "title": note["title"], "markdown": note["markdown"] + f"\n\n![验收](asset:{asset})"}, method="PUT")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        rows = call(f"/notes/{note['id']}/assets")["items"]
        if rows and rows[0]["thumbnail_status"] == "ready":
            break
        time.sleep(0.3)
    else:
        raise AssertionError("Thumbnail worker did not finish")
    assert hashlib.sha256(call(f"/assets/{asset}/download")).digest() == hashlib.sha256(image).digest()
    assert call(f"/assets/{asset}/thumbnail").startswith(b"\x89PNG")
    evidence.mkdir(parents=True, exist_ok=True)
    results = {"bootstrap": True, "note_save": True, "attachment_hash": True,
               "attachment_sha256": hashlib.sha256(image).hexdigest(), "thumbnail": True}
    for kind in ("note_markdown", "note_pdf"):
        job = call("/exports", {"kind": kind, "target_ids": [note["id"]]})
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            transfer = call(f"/transfers/{job['transfer_id']}")
            if transfer["state"] == "succeeded":
                break
            if transfer["state"] in {"failed", "cancelled"}:
                raise AssertionError(f"{kind} failed: {call('/jobs/' + job['job_id'])}")
            time.sleep(0.4)
        else:
            raise AssertionError(f"{kind} timed out")
        content = call(f"/transfers/{job['transfer_id']}/download")
        if kind == "note_pdf":
            (evidence / "rendered.pdf").write_bytes(content)
            pages = PdfReader(io.BytesIO(content)).pages
            text = "".join(page.extract_text() for page in pages)
            assert pages and "Windows packaging test" in text and "中文笔记" in text
        else:
            (evidence / "portable.zip").write_bytes(content)
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                assert all("\\" not in entry["path"] for entry in manifest["files"])
                assert any(name.startswith("assets/") for name in archive.namelist())
        results[kind] = True
    results.update(note_id=note["id"], asset_id=asset)
    (evidence / "service-smoke.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False))


def verify_restored(origin, evidence):
    expected = json.loads((evidence / "service-smoke.json").read_text(encoding="utf-8"))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar()))

    def get(path):
        with opener.open(origin + "/api/v1" + path, timeout=20) as response:
            return response.read()

    get("/bootstrap")
    note = json.loads(get("/notes/" + expected["note_id"]))["data"]
    assert "Windows packaging test" in note["markdown"]
    assert "asset:" + expected["asset_id"] in note["markdown"]
    assert hashlib.sha256(get("/assets/" + expected["asset_id"] + "/download")).hexdigest() == expected["attachment_sha256"]
    deadline = time.monotonic() + 60
    while True:
        try:
            assert get("/assets/" + expected["asset_id"] + "/thumbnail").startswith(b"\x89PNG")
            break
        except HTTPError as exc:
            if exc.code != 404 or time.monotonic() >= deadline:
                raise
            time.sleep(0.3)
    result = {"restored_note": True, "restored_attachment_sha256": True, "restored_thumbnail": True}
    (evidence / "service-restore.json").write_text(json.dumps(result), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--verify-restored", action="store_true")
    args = parser.parse_args()
    if args.verify_restored:
        verify_restored(args.origin, args.evidence)
    else:
        run(args.origin, args.evidence)
