"""Synthetic desktop/mobile viewport checks against real API/MySQL. Not a real phone."""

import os
import subprocess
import sys
import time
import json
from pathlib import Path
import httpx
from playwright.sync_api import expect, sync_playwright

assert os.environ.get("GULUNOTE_MODE") == "test"
env = {**os.environ, "GULUNOTE_ORIGINS": "http://127.0.0.1:8000"}
Path(os.environ["GULUNOTE_DATA_ROOT"], "runtime/maintenance.json").unlink(missing_ok=True)
Path(os.environ["GULUNOTE_DATA_ROOT"], "runtime/active.json").unlink(missing_ok=True)
root = Path(os.environ["GULUNOTE_DATA_ROOT"])
evidence = Path(os.getenv("GULUNOTE_EVIDENCE_DIR", str(root / "evidence")))
evidence.mkdir(parents=True, exist_ok=True)
log = open(root / "logs/browser-server.log", "w")
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:admin", "--factory", "--port", "8000"],
    env=env,
    stdout=log,
    stderr=log,
)
try:
    with httpx.Client(trust_env=False, base_url="http://127.0.0.1:8000") as c:
        for _ in range(100):
            try:
                b = c.get("/api/v1/bootstrap").json()["data"]
                break
            except Exception:
                time.sleep(0.1)
        from uuid import uuid4

        c.headers["X-CSRF-Token"] = b["csrf_token"]
        r = c.post(
            "/api/v1/notes",
            json=dict(
                operation_id=str(uuid4()),
                library_epoch=b["library_epoch"],
                title="浏览器验收",
                markdown="初始内容",
            ),
        )
        r.raise_for_status()
        nid = r.json()["data"]["id"]
    with httpx.Client(trust_env=False, base_url="http://127.0.0.1:8000") as c:
        b = c.get("/api/v1/bootstrap").json()["data"]
        c.headers["X-CSRF-Token"] = b["csrf_token"]
        e = c.post(
            "/api/v1/exports",
            json=dict(
                operation_id=str(uuid4()),
                library_epoch=b["library_epoch"],
                kind="note_pdf",
                target_ids=[nid],
            ),
        ).json()["data"]
        from app.core.config import Config
        from app.infrastructure.db import Database
        from app.worker.main import load_handlers, run_once

        load_handlers()
        db = Database(Config.load())
        for _ in range(20):
            run_once(db)
            j = c.get("/api/v1/jobs/" + e["job_id"]).json()["data"]
            if j["state"] in {"succeeded", "failed", "needs_confirmation"}:
                break
        assert j["state"] == "succeeded", j
        pdf = c.get("/api/v1/transfers/" + e["transfer_id"] + "/download").content
        assert pdf.startswith(b"%PDF")
        (evidence / "browser-check.pdf").write_bytes(pdf)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context()
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8000/notes/" + nid)
        page.get_by_role("tab", name="Markdown", exact=True).click()
        page.locator(".cm-content").wait_for(timeout=30000)
        with page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ) as saved:
            page.locator(".cm-content").fill("真实前后端保存测试")
        assert saved.value.ok
        with httpx.Client(trust_env=False, base_url="http://127.0.0.1:8000") as c:
            assert c.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == "真实前后端保存测试"
        page.evaluate("navigator.serviceWorker.ready")
        page.reload()
        page.get_by_role("tab", name="Markdown", exact=True).click()
        page.locator(".cm-content").wait_for()
        context.set_offline(True)
        page.locator(".cm-content").fill("离线草稿必须保留")
        expect(page.get_by_text("有本机修改，等待核对", exact=True)).to_be_visible()
        page.reload()
        # 刷新后先并列展示草稿与原件。不能把旧窗口的草稿直接当作服务端正文。
        versions = page.locator(".draft-comparison pre")
        expect(versions.first).to_contain_text("离线草稿必须保留")
        expect(versions.last).to_contain_text("真实前后端保存测试")
        context.set_offline(False)
        preview = page.locator('.writing-grid[data-mode="read"] .reading-block')
        expect(preview).to_contain_text("离线草稿必须保留", timeout=20000)
        expect(versions).to_have_count(0)
        with httpx.Client(trust_env=False, base_url="http://127.0.0.1:8000") as c:
            assert c.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == "离线草稿必须保留"
        page.set_viewport_size({"width": 390, "height": 844})
        page.reload()
        expect(preview).to_contain_text("离线草稿必须保留")
        # A quick window can revisit different sources without leaving the route.
        # Exercise actual same-document Back and Forward entries with separate drafts.
        page.goto("http://127.0.0.1:8000/captures?quick=1&source=" + nid)
        box = page.locator(".capture-compose")
        field = box.get_by_role("textbox", name="速记内容")
        expect(field).to_be_enabled()
        page.evaluate("""() => {
            const current = location.href, state = history.state;
            history.replaceState({ ...state, key: "quick" }, "", "/captures?quick=1");
            history.pushState({ ...state, idx: state.idx + 1 }, "", current);
        }""")
        field.fill("来自原笔记的草稿")
        box.get_by_label("添加附件").set_input_files(
            dict(name="仅属于原笔记.txt", mimeType="text/plain", buffer=b"original")
        )
        attachment = box.get_by_role("button", name="仅属于原笔记.txt ×")
        expect(attachment).to_be_visible()
        page.go_back()
        expect(field).to_be_enabled()
        expect(field).to_have_value("")
        expect(attachment).to_have_count(0)
        field.fill("无来源的速记")
        page.go_forward()
        expect(field).to_have_value("来自原笔记的草稿")
        expect(attachment).to_be_visible()
        page.go_back()
        expect(field).to_have_value("无来源的速记")
        expect(attachment).to_have_count(0)
        assert not errors, errors
        result = {
            "pdf_real_render": "passed",
            "desktop_real_save": "passed",
            "offline_reload_reconnect": "passed",
            "mobile_viewport": "passed",
            "capture_history_draft_isolation": "passed",
            "real_phone": "not_verified",
            "browser": browser.version,
            "console_errors": errors,
        }
        (evidence / "browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps(result, ensure_ascii=False))
        browser.close()
finally:
    server.terminate()
    server.wait(timeout=10)
    log.close()
