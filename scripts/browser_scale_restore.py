"""Real local browser performance and restore/old-draft isolation, on synthetic data only."""

import json
from math import ceil
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from uuid import uuid4
import httpx
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect
from sqlalchemy import text
from sqlalchemy.engine import make_url
from app.core.config import Config
from app.infrastructure.db import Database
from app.main import create_app
from app.supervisor.backup import backup
from acceptance_environment import restore_test_copy

cfg = Config.load()
assert cfg.mode == "test" and "test" in cfg.root.parts
assert make_url(cfg.db_url).database.startswith("gulunote_test")
db = Database(cfg)
with db.engine.connect() as connection:
    assert connection.scalar(text("SELECT COUNT(*) FROM notes")) == 0
evidence = Path(os.environ.get("GULUNOTE_EVIDENCE_DIR", cfg.root / "evidence"))
evidence.mkdir(parents=True, exist_ok=True)
body = ("用于测量本机千篇笔记，不含用户资料。\n" * 300)[:5000]
with TestClient(create_app(cfg, management=True)) as api:
    boot = api.get("/api/v1/bootstrap").json()["data"]
    api.headers["X-CSRF-Token"] = boot["csrf_token"]
    ids = []
    for i in range(1000):
        response = api.post(
            "/api/v1/notes",
            json={
                "operation_id": str(uuid4()),
                "library_epoch": boot["library_epoch"],
                "title": f"规模验证{i:04}",
                "markdown": body,
            },
        )
        assert response.status_code == 200
        ids.append(response.json()["data"]["id"])

origin = "http://127.0.0.1:8012"
env = {**os.environ, "GULUNOTE_PORT": "8012", "GULUNOTE_ORIGINS": origin}
log = (evidence / "server.log").open("w")
process = None


def start():
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.supervisor.main"], env=env, stdout=log, stderr=log
    )
    for _ in range(100):
        try:
            if httpx.get(origin + "/api/v1/health/ready", trust_env=False).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        assert proc.poll() is None
        time.sleep(0.1)
    raise AssertionError("Server readiness timeout")


def stop(proc):
    proc.terminate()
    proc.wait(timeout=30)


def timings(values):
    values.sort()
    return {
        "samples": len(values),
        "p50_ms": round(statistics.median(values), 2),
        "p95_ms": round(values[ceil(len(values) * 0.95) - 1], 2),
        "max_ms": round(max(values), 2),
    }


results = {
    "notes": 1000,
    "characters_per_note": len(body),
    "environment": "local headless Chromium, real HTTP API and MySQL; no network throttle",
}
try:
    process = start()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(
            accept_downloads=True, viewport={"width": 1440, "height": 900}
        )
        page = context.new_page()
        started = time.perf_counter()
        page.goto(origin + "/home")
        page.locator(".home-board .row-title").first.wait_for(timeout=60000)
        results["cold_home_load_ms"] = round((time.perf_counter() - started) * 1000, 2)
        page.goto(origin + "/search")
        page.get_by_label("关键词", exact=True).wait_for(timeout=60000)
        searches, opens = [], []
        for i in range(30):
            title = f"规模验证{i:04}"
            started = time.perf_counter()
            page.get_by_label("关键词", exact=True).fill(title)
            row = page.locator(".result-row").filter(has_text=title)
            expect(row).to_have_count(1, timeout=10000)
            expect(row).to_be_visible()
            searches.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            row.click()
            expect(page.get_by_label("笔记标题", exact=True)).to_have_value(title)
            # Search links with a text match open at the original Markdown offset.
            page.locator(".writing-grid .cm-content:visible, .writing-grid .reading-block:visible").first.wait_for()
            opens.append((time.perf_counter() - started) * 1000)
            page.go_back()
            page.get_by_label("关键词", exact=True).wait_for()
        results["search_including_250ms_debounce"] = timings(searches)
        results["open_cached_note"] = timings(opens)
        page.goto(origin + "/notes/" + ids[0])
        page.get_by_role("tab", name="Markdown", exact=True).click()
        page.locator(".cm-content").wait_for()
        page.evaluate("document.documentElement.style.zoom='2'")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")
        more = page.get_by_role("button", name="笔记更多操作", exact=True)
        expect(more).to_be_visible()
        more.click()
        expect(page.get_by_role("menuitem", name="创建历史版本", exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        expect(more).to_be_focused()
        page.screenshot(path=str(evidence / "zoom-200-simulation.png"), full_page=True)
        results["css_zoom_200_simulation"] = (
            "passed; browser menu zoom and phone keyboard not verified"
        )
        page.evaluate("document.documentElement.style.zoom=''")
        stop(process)
        process = None
        snapshot = cfg.root / "backups/acceptance.zip"
        backup(db, snapshot)
        context.set_offline(True)
        page.locator(".cm-content").fill("恢复前仍打开页面中的旧草稿")
        page.wait_for_timeout(3600)
        restored = restore_test_copy(db, snapshot)
        assert restored["epoch"] != boot["library_epoch"]
        process = start()
        context.set_offline(False)
        retry = page.get_by_role("button", name="重试同步", exact=True)
        if not retry.is_visible():
            page.get_by_role("button", name="同步与草稿", exact=True).first.click()
        retry.click()
        expect(page.locator(".sync-status")).to_contain_text("隔离", timeout=60000)
        page.wait_for_timeout(5500)
        with httpx.Client(base_url=origin, trust_env=False) as api:
            actual = api.get("/api/v1/notes/" + ids[0]).json()["data"]
            assert actual["markdown"] == body and actual["revision"] == "1"
            assert api.get("/api/v1/bootstrap").json()["data"]["library_epoch"] == restored["epoch"]
        with page.expect_download() as download:
            page.get_by_role("button", name="取出本机草稿", exact=True).click()
        exported = json.loads(download.value.path().read_text())
        [draft] = exported["drafts"]
        assert draft["body"] == "恢复前仍打开页面中的旧草稿"
        assert draft["epoch"] == boot["library_epoch"] and draft["noteId"] == ids[0]
        operations = sorted(exported["outbox"], key=lambda row: int(row["body"]["client_seq"]))
        assert operations and operations[0]["blocked_reason"]
        parent = None
        for op in operations:
            assert op["body"]["markdown"] == draft["body"]
            assert op["library_epoch"] == op["body"]["library_epoch"] == draft["epoch"]
            assert op["note_id"] == draft["noteId"] and op["key"] == draft["key"]
            assert op.get("after") == parent
            parent = op["operation_id"]
        results["retained_operations"] = len(operations)
        results["real_backup_restore_with_old_open_editor"] = "passed"
        results["old_draft_exportable_and_restored_note_unchanged"] = "passed"
        results["browser"] = browser.version
        browser.close()
    (evidence / "result.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))
finally:
    if process and process.poll() is None:
        stop(process)
    log.close()
    db.engine.dispose()
