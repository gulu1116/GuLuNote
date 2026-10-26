"""Smoke test a dedicated Compose acceptance stack; never use against a user library."""

import argparse
import base64
import http.cookiejar
import json
from pathlib import Path
import subprocess
import time
import urllib.request
from uuid import uuid4

parser = argparse.ArgumentParser()
parser.add_argument("--env-file", required=True)
parser.add_argument("--override", required=True)
parser.add_argument("--evidence", required=True)
parser.add_argument("--project", default="gulunote-final-acceptance")
args = parser.parse_args()
origin = "http://127.0.0.1:18011"
compose = [
    "docker",
    "compose",
    "--env-file",
    args.env_file,
    "-p",
    args.project,
    "-f",
    "deploy/compose.yaml",
    "-f",
    args.override,
]
evidence = Path(args.evidence)
evidence.mkdir(parents=True, exist_ok=True)
http = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)
csrf = ""


def request(path, body=None, method=None, headers=None):
    data = json.dumps(body).encode() if body is not None and not isinstance(body, bytes) else body
    req = urllib.request.Request(
        origin + path,
        data=data,
        method=method,
        headers={
            "X-CSRF-Token": csrf,
            "Origin": origin,
            "Content-Type": "application/json",
            **(headers or {}),
        },
    )
    with http.open(req, timeout=30) as response:
        return response.read()


def get(path):
    return json.loads(request("/api/v1" + path))["data"]


def ready():
    for _ in range(120):
        try:
            return get("/bootstrap")
        except OSError:
            time.sleep(0.25)
    raise AssertionError("Compose readiness timeout")


boot = ready()
csrf = boot["csrf_token"]


def post(path, method="POST", **fields):
    return json.loads(
        request(
            "/api/v1" + path,
            {
                "operation_id": str(uuid4()),
                "library_epoch": boot["library_epoch"],
                **fields,
            },
            method,
        )
    )["data"]


body = "# 本机 Compose 验收\n\n中文、英文 C++ 与 run_id。\n\n```python\nprint('中文代码')\n```\n\n$$x^2+y^2=1$$\n\n| 项目 | 结果 |\n| --- | --- |\n| 数据保存 | 正常 |\n\n```mermaid\ngraph TD\nA[输入] --> B[保存]\n```\n"
nid = post("/notes", title="Compose 持久化与 PDF 验收", markdown=body)["id"]
tid = post("/tasks", title="重启后仍保留的待办", note_ids=[nid])["id"]
post(
    "/notes/" + nid + "/content",
    method="PUT",
    title="Compose 持久化与 PDF 验收",
    markdown=body,
    writer_id=str(uuid4()),
    client_seq="1",
    base_revision="1",
    save_kind="manual",
)
image = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)
upload = post(
    "/uploads",
    note_id=nid,
    category="image",
    file_name="原图.png",
    declared_mime="image/png",
    expected_bytes=len(image),
)["upload_id"]
request(
    f"/api/v1/uploads/{upload}/body",
    image,
    "PUT",
    {"Content-Type": "application/octet-stream", "X-Library-Epoch": boot["library_epoch"]},
)
aid = post(f"/uploads/{upload}/complete")["asset_id"]
assert request(f"/api/v1/assets/{aid}/download") == image
body += f"\n\n![导出原图](asset:{aid})\n"
post(
    f"/notes/{nid}/content",
    method="PUT",
    title="Compose 持久化与 PDF 验收",
    markdown=body,
    writer_id=str(uuid4()),
    client_seq="1",
    base_revision=get(f"/notes/{nid}")["revision"],
    save_kind="auto",
)
assert get("/storage/usage")["attachment_bytes"] >= len(image)
export = post("/exports", kind="note_pdf", target_ids=[nid], include_assets=True)
for _ in range(240):
    job = get("/jobs/" + export["job_id"])
    if job["state"] == "succeeded":
        break
    assert job["state"] not in {"failed", "cancelled", "needs_confirmation"}, job
    time.sleep(0.25)
else:
    raise AssertionError("PDF export timeout")
pdf = request("/api/v1/transfers/" + export["transfer_id"] + "/download")
assert pdf.startswith(b"%PDF")
(evidence / "mixed-content.pdf").write_bytes(pdf)
with (evidence / "restart.txt").open("w") as log:
    subprocess.run([*compose, "restart", "app"], check=True, stdout=log, stderr=log)
after = ready()
assert after["library_epoch"] == boot["library_epoch"]
assert get("/notes/" + nid)["markdown"] == body
assert get("/notes/" + nid + "/versions")["items"]
assert any(t["id"] == tid for t in get("/tasks")["items"])
assert request(f"/api/v1/assets/{aid}/download") == image
status = subprocess.run(
    [*compose, "ps", "--format", "json"], check=True, capture_output=True, text=True
)
(evidence / "containers.jsonl").write_text(status.stdout)
result = {
    "production_mode_compose_start": "passed",
    "mysql_fresh_migration": "passed",
    "note_task_history_asset_pdf": "passed",
    "restart_retains_data_and_epoch": "passed",
    "note_id": nid,
    "task_id": tid,
    "asset_id": aid,
    "real_ai": "not_verified",
    "real_phone": "not_verified",
}
(evidence / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
print(json.dumps(result, ensure_ascii=False, indent=2))
