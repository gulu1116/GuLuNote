"""Real HTTP browser recovery, drafts and uncertain-save receipts in a test library."""
import argparse
import json
from pathlib import Path
import time
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from workspace_browser import ensure_test_origin


def conflicting_edits(browser, desktop, url, original, errors):
    """Two independent devices edit the same revision. Neither can silently replace the other."""
    phone = browser.new_page(viewport={"width": 390, "height": 900}, is_mobile=True, has_touch=True)
    phone.on("pageerror", lambda e: errors.append(str(e)))
    for page in (desktop, phone):
        page.goto(url)
        page.get_by_role("tab", name="Markdown", exact=True).click()
        expect(page.locator(".cm-content")).to_contain_text(original)
    draft, remote = "手机端未同步的草稿", "电脑端修改-" + "a" * 160
    phone.context.set_offline(True)
    phone.locator(".cm-content").fill(draft)
    expect(phone.locator(".sync-status")).to_contain_text("待同步", timeout=15000)
    with desktop.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/content")) as saved:
        desktop.locator(".cm-content").fill(remote)
    assert saved.value.ok
    phone.context.set_offline(False)
    panel = phone.get_by_role("region", name="请核对本机与服务版本")
    expect(panel).to_contain_text(draft, timeout=25000)
    expect(panel).to_contain_text(remote)
    for width in (320, 390, 820):
        phone.set_viewport_size({"width": width, "height": 900})
        assert panel.evaluate("""el => [el, ...el.querySelectorAll('pre')]
            .every(node => node.scrollWidth <= node.clientWidth + 1)""")
    collapse = phone.get_by_role("button", name="收起同步与草稿", exact=True)
    if collapse.is_visible():
        collapse.click()
    with phone.expect_download() as download:
        panel.get_by_role("button", name="下载草稿").click()
    assert download.value.path().read_text(encoding="utf-8") == draft
    panel.get_by_role("button", name="核对并手工合并").click()
    merged = remote + " / " + draft
    panel.get_by_label("核对并编辑合并正文").fill(merged)
    panel.get_by_role("button", name="采用合并正文").click()
    phone.get_by_role("dialog").get_by_role("button", name="采用所选内容").click()
    expect(panel).to_have_count(0)
    expect(phone.get_by_text("已保存到本地服务", exact=True)).to_be_visible(timeout=15000)
    desktop.reload()
    expect(desktop.locator(".cm-content")).to_contain_text(merged)
    phone.close()


def run(origin, lan_origin, output):
    ensure_test_origin(origin)
    output.mkdir(parents=True, exist_ok=True)
    client = httpx.Client(base_url=origin + "/api/v1", trust_env=False, timeout=10)
    boot = client.get("/bootstrap").json()["data"]
    if not boot["capabilities"]["ai"]:
        # A new test library starts with AI disabled. Enable it only for local mock fixtures.
        assert all(row["kind"] == "mock" for row in client.get("/providers").json()["data"]["items"])
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            settings = browser.new_page()
            settings.goto(origin + "/settings/ai")
            settings.get_by_role("button", name="开启 AI 调用", exact=True).click()
            settings.get_by_role("button", name="确认保存", exact=True).click()
            expect(settings.get_by_role("button", name="开启 AI 调用", exact=True)).to_have_count(0)
            browser.close()
        boot = client.get("/bootstrap").json()["data"]
        assert boot["capabilities"]["ai"]
    client.headers["x-csrf-token"] = boot["csrf_token"]

    def write(path, **fields):
        response = client.post(path, json={"operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], **fields})
        response.raise_for_status()
        return response.json()["data"]

    if client.get("/runtime/access").json()["data"]["state"] != "running":
        write("/runtime/lan", action="enable")
    for _ in range(100):
        if client.get("/runtime/access").json()["data"]["state"] == "running":
            break
        time.sleep(.1)
    else:
        raise AssertionError("LAN did not start")
    title = "局域网恢复验收-" + uuid4().hex[:6]
    folder = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    note = write("/notes", title=title, markdown="服务器原文", folder_id=folder)
    note_id = note["id"]
    provider = write("/providers", display_name=title, kind="mock", model="mock", endpoint="")
    errors = []
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        def offline(route):
            route.abort("connectionfailed")
        context.route("**/api/v1/**", offline)
        page.goto(lan_origin + "/notes/" + note_id)
        expect(page.get_by_text("暂时无法连接服务器", exact=False).first).to_be_visible()
        expect(page.locator(".sync-status")).to_have_count(0)
        assert page.evaluate("isSecureContext") is False
        context.unroute("**/api/v1/**", offline)
        expect(page.get_by_label("笔记标题", exact=True)).to_have_value(title, timeout=20000)
        expect(page.get_by_text("暂时无法连接服务器", exact=False)).to_have_count(0)
        results["first_load_failure_recovers_without_reload"] = True
        page.get_by_role("tab", name="Markdown", exact=True).click()
        editor = page.locator(".cm-content")
        expect(editor).to_contain_text("服务器原文")
        # Cached page and an already stored sync cursor must also recover after reload.
        context.route("**/api/v1/**", offline)
        page.reload()
        expect(page.get_by_label("笔记标题", exact=True)).to_have_value(title)
        expect(page.locator(".cm-content")).to_contain_text("服务器原文")
        editor = page.locator(".cm-content")
        text = "断线期间的完整草稿，恢复后只能保存一次。"
        editor.fill(text)
        expect(page.locator(".sync-status")).to_contain_text("待同步", timeout=15000)
        page.get_by_role("button", name="收起同步与草稿", exact=True).click()
        expect(page.locator(".sync-status")).to_have_count(0)
        page.wait_for_timeout(5500)
        expect(page.locator(".sync-status")).to_have_count(0)
        page.get_by_role("button", name="同步与草稿", exact=True).click()
        expect(page.locator(".sync-status")).to_be_visible()
        with page.expect_download() as download:
            page.get_by_role("button", name="取出本机草稿", exact=True).click()
        draft_path = output / "local-drafts.json"
        download.value.save_as(str(draft_path))
        assert text in draft_path.read_text()
        context.unroute("**/api/v1/**", offline)
        for _ in range(100):
            saved = client.get("/notes/" + note_id).json()["data"]
            if saved["markdown"] == text:
                break
            page.wait_for_timeout(200)
        else:
            raise AssertionError("Offline draft did not synchronize")
        try:
            expect(page.get_by_text("暂时无法连接服务器", exact=False)).to_have_count(0, timeout=10000)
        except AssertionError:
            page.screenshot(path=str(output / "recovery-failure.png"), full_page=True)
            raise
        expect(page.get_by_text("Failed to fetch", exact=False)).to_have_count(0)
        expect(page.get_by_text("请核对本机与服务版本", exact=True)).to_have_count(0)
        expect(page.get_by_text("已保存到本地服务", exact=True)).to_be_visible()
        expect(page.locator(".cm-content")).to_contain_text(text)
        page.screenshot(path=str(output / "recovered-draft.png"), full_page=True)
        results["cache_cursor_draft_export_collapse_and_automatic_sync"] = True
        # Server commits the first save; its response is deliberately lost.
        before = int(saved["revision"])
        attempts = []
        lost = False

        def uncertain(route):
            nonlocal lost
            if route.request.method != "PUT":
                return route.continue_()
            attempts.append(route.request.post_data_json["operation_id"])
            if not lost:
                lost = True
                response = route.fetch()
                assert response.status == 200
                route.abort("connectionfailed")
            else:
                route.continue_()

        context.route("**/api/v1/notes/" + note_id + "/content", uncertain)
        final_text = "响应丢失后的正文仍保持完整，不重复提交。"
        # A known receipt is sufficient. Requiring two PUTs would reward a duplicate write.
        with page.expect_response(lambda r: bool(attempts) and
                                  r.url.startswith(lan_origin + "/api/v1/operations/" + attempts[0] + "?")) as receipt:
            page.locator(".cm-content").fill(final_text)
        result = receipt.value.json()["data"]
        assert result["state"] == "committed" and result["result"]["operation_id"] == attempts[0]
        expect(page.get_by_text("已保存到本地服务", exact=True)).to_be_visible()
        assert len(attempts) == 1
        saved = client.get("/notes/" + note_id).json()["data"]
        assert saved["markdown"] == final_text
        assert int(saved["revision"]) == before + 1, saved["revision"]
        expect(page.get_by_text("暂时无法连接服务器", exact=False)).to_have_count(0, timeout=10000)
        context.unroute("**/api/v1/notes/" + note_id + "/content", uncertain)
        page.reload()
        expect(page.locator(".cm-content")).to_contain_text(final_text)
        page.get_by_role("button", name="收藏笔记", exact=True).click()
        expect(page.get_by_role("button", name="取消收藏", exact=True)).to_be_visible()
        results["lost_save_receipt_reuses_operation_and_survives_reload"] = True
        results["lan_note_favorite"] = True
        page.goto(lan_origin + "/assistant?notes=" + note_id + "&account=" + provider["id"])
        page.get_by_label("问题", exact=True).fill("概括这篇笔记")
        page.get_by_role("button", name="发送问题", exact=True).click()
        expect(page.get_by_role("button", name="发送问题", exact=True)).to_be_visible(timeout=30000)
        expect(page.locator(".answer-body").last).to_contain_text("模拟回答")
        results["lan_assistant_mock_roundtrip"] = True
        page.goto(lan_origin + "/settings/connection")
        expect(page.get_by_role("button", name="关闭局域网访问", exact=True)).to_be_disabled()
        results["lan_cannot_manage_server"] = True
        conflicting_edits(browser, page, lan_origin + "/notes/" + note_id, final_text, errors)
        results["lan_conflict_narrow_layout_export_and_explicit_merge"] = True
        assert not errors, errors
        results["page_errors"] = errors
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False), flush=True)
    client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--lan-origin", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.origin.rstrip("/"), args.lan_origin.rstrip("/"), args.output)
