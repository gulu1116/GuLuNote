"""Exercise user journeys against a real isolated API, MySQL and built frontend.

Run via acceptance_environment.py. External models are never called here.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx
from playwright.sync_api import sync_playwright, expect
from app.core.config import Config

cfg = Config.load()
assert cfg.mode == "test" and "test" in cfg.root.parts
out = Path(os.environ["GULUNOTE_EVIDENCE_DIR"])
out.mkdir(parents=True, exist_ok=True)
phase = os.getenv("GULUNOTE_USABILITY_PHASE", "layout")
origin = "http://127.0.0.1:8028"
env = {**os.environ, "GULUNOTE_PORT": "8028", "GULUNOTE_ORIGINS": origin}
results = {}
log = (out / "server.log").open("w")
server = subprocess.Popen([sys.executable, "-m", "app.supervisor.main"], env=env, stdout=log, stderr=log)
try:
    with httpx.Client(base_url=origin, trust_env=False) as api:
        for _ in range(150):
            try:
                boot = api.get("/api/v1/bootstrap").json()["data"]
                break
            except (httpx.HTTPError, KeyError):
                assert server.poll() is None
                time.sleep(0.1)
        else:
            raise AssertionError("isolated API not ready")
        api.headers["X-CSRF-Token"] = boot["csrf_token"]

        def post(path, **fields):
            response = api.post("/api/v1" + path, json={
                "operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], **fields})
            assert response.is_success, response.text
            return response.json()["data"]

        note = post("/notes", title="验收笔记", markdown="第一段\n\n第二段\n\n第三段")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1366, "height": 768}, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def visit(path):
                page.goto(origin + path, wait_until="domcontentloaded")
                expect(page.locator(".sidebar-foot")).to_contain_text("本地服务已连接")
                page.evaluate("document.fonts.ready")

            if phase == "layout":
                for width, height in [(1024, 640), (1280, 720), (1366, 768), (1920, 1080), (2560, 1440)]:
                    page.set_viewport_size({"width": width, "height": height})
                    visit("/home")
                    dims = page.evaluate("""() => ({w:innerWidth,h:innerHeight,sw:document.documentElement.scrollWidth,
                      sh:document.documentElement.scrollHeight,shell:document.querySelector('.shell').getBoundingClientRect().width})""")
                    assert dims["sw"] <= width and dims["sh"] <= height + 1, dims
                    assert dims["shell"] == width
                    assert page.locator(".hero").count() == 0
                    results[f"desktop_{width}x{height}"] = dims
                page.set_viewport_size({"width":1366,"height":768})
                handle = page.get_by_role("separator", name="调整导航宽度", exact=True)
                before = page.locator(".sidebar").bounding_box()["width"]
                box = handle.bounding_box()
                page.mouse.move(box["x"]+3, box["y"]+80)
                page.mouse.down(); page.mouse.move(box["x"]+83, box["y"]+80, steps=10); page.mouse.up()
                after = page.locator(".sidebar").bounding_box()["width"]
                assert after > before + 60
                page.reload(); expect(page.locator(".sidebar-foot")).to_contain_text("本地服务已连接")
                assert abs(page.locator(".sidebar").bounding_box()["width"] - after) < 2
                handle.focus(); page.keyboard.press("Home")
                assert page.locator(".sidebar").bounding_box()["width"] == 180
                page.get_by_role("button", name="收起导航", exact=True).click()
                expect(page.get_by_role("button", name="展开导航", exact=True)).to_be_visible()
                page.get_by_role("button", name="展开导航", exact=True).click()
                results["navigation_mouse_keyboard_persistence_collapse"] = "passed"
                visit("/notes/"+note["id"])
                page.get_by_role("tab",name="分栏",exact=True).click()
                expect(page.locator('.writing-grid')).to_have_attribute('data-mode','split')
                page.set_viewport_size({"width":850,"height":640})
                expect(page.get_by_role("tab",name="编辑",exact=True)).to_have_attribute("aria-selected","true")
                expect(page.locator('.source-block')).to_be_visible()
                results["split_resize_keeps_editing_and_truthful_mode"] = "passed"
                page.screenshot(path=str(out/"compact-editor.png"))
            assert not errors, errors
            browser.close()
    (out / "results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
    print(json.dumps(results,ensure_ascii=False))
finally:
    server.terminate()
    try:
        server.wait(timeout=20)
    except subprocess.TimeoutExpired:
        server.kill(); server.wait()
    log.close()
