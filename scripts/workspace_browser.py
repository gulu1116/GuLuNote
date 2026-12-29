"""Real browser journeys against an isolated MySQL library, using synthetic fixtures.

Requires GULUNOTE_MODE=test and the supplied origin to match that test database.
This runner does not log in or copy credentials. Run real-model acceptance separately.
"""

import argparse
import json
import re
from pathlib import Path
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from app.core.config import Config
from app.infrastructure.db import Database
from sqlalchemy.engine import make_url


def mock_bootstrap(client, origin):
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
    return boot


def check_assistant(origin, ROOT):
    api = httpx.Client(base_url=origin + "/api/v1", trust_env=False)
    b = mock_bootstrap(api, origin)
    api.headers["X-CSRF-Token"] = b["csrf_token"]

    def post(path, **fields):
        r = api.post(
            path,
            json={"operation_id": str(uuid4()), "library_epoch": b["library_epoch"], **fields},
        )
        assert r.is_success, r.text
        return r.json()["data"]

    name = "会话验收-" + uuid4().hex[:6]
    n = post(
        "/notes", title=name, markdown="验收事实：交付日期是 2026 年 12 月 1 日。负责人是小林。"
    )
    pa = post("/providers", display_name=name + "甲", kind="mock")
    pb = post("/providers", display_name=name + "乙", kind="mock")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(service_workers="block", viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx.new_page()
        page.set_default_timeout(20000)
        errors = []
        sent = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: sent.append(r.post_data_json)
            if r.url.endswith("/ai/questions") and r.method == "POST"
            else None,
        )

        def ask(text):
            count = page.locator(".answer-body").count()
            page.get_by_label("问题", exact=True).fill(text)
            page.get_by_label("问题", exact=True).press("Enter")
            expect(page.locator(".answer-body")).to_have_count(count + 1)
            expect(page.get_by_role("button", name="发送问题", exact=True)).to_be_visible()

        page.goto(origin + "/assistant?notes=" + n["id"])
        page.get_by_label("服务商与模型").select_option(pa["id"])
        ask(name + "的交付日期是什么？")
        page.get_by_role("button", name="管理 AI 服务", exact=True).click()
        page.locator(".service-picker button").filter(has_text=name + "乙").click()
        card = page.locator(".service-block").filter(
            has=page.get_by_role("heading", name=name + "乙", exact=True)
        )
        card.get_by_role("button", name="开始提问", exact=True).click()
        expect(page.get_by_label("服务商与模型")).to_have_value(pb["id"])
        expect(page.locator(".assistant-scope")).to_contain_text("全部笔记")
        expect(page.locator(".conversation-entry")).to_have_count(0)
        ask(name + "负责人是谁？")
        assert sent[-1]["provider_id"] == pb["id"] and not sent[-1].get("session_id")
        page.get_by_role(
            "button", name=name + "的交付日期是什么？ 自由提问 · 1 轮", exact=True
        ).click()
        expect(page.get_by_label("服务商与模型")).to_have_value(pa["id"])
        expect(page.locator(".answer-body")).to_have_count(1)
        ask("再说明负责人。")
        assert sent[-1]["provider_id"] == pa["id"] and sent[-1].get("session_id")
        page.get_by_role(
            "button", name="重命名对话：" + name + "的交付日期是什么？", exact=True
        ).click()
        page.get_by_label("对话名称", exact=True).fill(name + "项目讨论")
        page.get_by_role("button", name="保存名称", exact=True).click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        page.get_by_label("查找对话", exact=True).fill(name + "项目讨论")
        expect(page.locator(".conversation-open")).to_have_count(1)
        page.get_by_label("查找对话", exact=True).fill("")
        page.evaluate("id=>localStorage.setItem('gulunote.provider', id)", pb["id"])
        ask("请继续核对交付日期。")
        assert sent[-1]["provider_id"] == pa["id"]
        page.get_by_role("button", name=name + "项目讨论 自由提问 · 3 轮", exact=True).click()
        expect(page.locator(".answer-body")).to_have_count(3)
        composer = page.get_by_label("问题", exact=True)
        before = len(sent)
        composer.fill("第一行")
        composer.press("Shift+Enter")
        composer.type("第二行")
        expect(composer).to_have_value("第一行\n第二行")
        composer.dispatch_event("keydown", {"key": "Enter", "code": "Enter", "isComposing": True, "keyCode": 229})
        assert len(sent) == before, "IME confirmation must not send a question"
        composer.fill("")
        page.get_by_text("筛选对话", exact=True).click()
        page.get_by_label("对话账号筛选", exact=True).select_option(pb["id"])
        expect(page.locator(".conversation-open")).to_have_count(1)
        expect(page.locator(".conversation-open")).to_contain_text(name + "负责人")
        page.get_by_label("对话账号筛选", exact=True).select_option("")
        overview = api.get("/ai/sessions").json()["data"]
        expect(page.locator(".conversation-open")).to_have_count(len(overview["items"]))
        paged = overview["next_offset"] is not None
        if paged:
            next_page = api.get("/ai/sessions", params={"offset": overview["next_offset"]}).json()["data"]
            page.get_by_role("button", name="加载更多对话", exact=True).click()
            expect(page.locator(".conversation-open")).to_have_count(len(overview["items"]) + len(next_page["items"]))
        # No receipt: an unknown outcome must never automatically issue a second paid request.
        page.route("**/api/v1/ai/questions", lambda route: route.abort("failed"))
        composer.fill("断网后的问题必须保留")
        composer.press("Enter")
        expect(page.locator(".conversation-entry").last).to_contain_text("断网后的问题必须保留")
        expect(page.locator(".conversation-entry").last.get_by_role("button", name="用当前配置重试", exact=True)).to_be_visible()
        expect(page.locator(".conversation-entry").last).to_contain_text("原问题待核对")
        page.unroute("**/api/v1/ai/questions")
        page.locator(".conversation-entry").last.get_by_role("button", name="用当前配置重试", exact=True).click()
        expect(page.locator(".conversation-entry").last).to_contain_text("原问题待核对，未重发")
        assert len(sent) == before + 1

        # Lose the acknowledgement after the service commits. The response can also
        # arrive via the history refresh before the user needs to check the receipt.
        def lose_reply(route):
            assert route.fetch().ok
            route.abort("failed")

        page.route("**/api/v1/ai/questions", lose_reply, times=1)
        composer.fill("回执丢失后核对日期")
        composer.press("Enter")
        expect(page.locator(".conversation-entry").last).to_contain_text("回执丢失后核对日期")
        last = page.locator(".conversation-entry").last
        expect(last).to_contain_text(re.compile("原问题待核对|模拟回答"))
        if last.get_by_role("button", name="用当前配置重试", exact=True).is_visible():
            last.get_by_role("button", name="用当前配置重试", exact=True).click()
        expect(page.locator(".answer-body")).to_have_count(4)
        assert len(sent) == before + 2

        # Hold only the progress read. The real receipt already identifies the new conversation.
        composer.fill("")
        page.get_by_role("button", name="新对话", exact=True).click()
        expect(page.locator(".conversation-entry")).to_have_count(0)
        held = []
        page.route("**/api/v1/ai/requests/*", lambda route: held.append(route), times=1)
        question = name + "后台核对交付日期"
        composer.fill(question)
        with page.expect_request("**/api/v1/ai/requests/*"):
            composer.press("Enter")
        current = page.locator(".conversation-open").filter(has_text=question)
        expect(current).to_contain_text("生成中")
        assert len(held) == 1 and not sent[-1].get("session_id")
        page.locator(".conversation-open").filter(has_text=name + "项目讨论").click()
        expect(page.locator(".answer-body")).to_have_count(4)
        composer.fill("浏览其他对话时正在写的内容")
        held[0].continue_()
        expect(current).not_to_contain_text("生成中")
        expect(page.locator(".answer-body")).to_have_count(4)
        expect(composer).to_have_value("浏览其他对话时正在写的内容")
        composer.fill("")
        current.click()
        expect(page.locator(".answer-body")).to_have_count(1)
        expect(page.locator(".question-bubble")).to_contain_text(question)
        assert len(sent) == before + 3

        page.get_by_role("button", name="保存为新笔记", exact=True).click()
        dialog = page.get_by_role("dialog", name="保存为新笔记")
        title = dialog.get_by_label("笔记标题")
        expect(title).to_have_value(question)
        title.fill(name + "结论")
        body = dialog.get_by_label("笔记正文")
        assert body.input_value().strip()
        body.fill("核对后的交付计划")
        dialog.get_by_role("button", name="保存笔记", exact=True).click()
        expect(dialog).to_have_count(0)
        expect(page.get_by_text("已保存为新笔记", exact=True)).to_be_visible()
        link = page.get_by_role("link", name="打开保存的笔记")
        expect(link).to_be_visible()
        saved = api.get(link.get_attribute("href")).json()["data"]
        assert saved["title"] == name + "结论" and saved["id"] != n["id"]
        assert "核对后的交付计划" in saved["markdown"] and n["id"] in saved["markdown"]
        expect(page.locator(".question-bubble")).to_contain_text(question)
        for w, h in [(1440, 900), (1024, 768), (390, 844)]:
            page.set_viewport_size({"width": w, "height": h})
            if w < 1100 and page.locator(".assistant-history").is_visible():
                page.locator(".assistant-history").get_by_role(
                    "button", name="收起对话列表", exact=True
                ).click()
            expect(page.get_by_label("问题", exact=True)).to_be_visible()
            box = page.get_by_label("问题", exact=True).bounding_box()
            assert box["y"] + box["height"] <= h, (w, box)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
            page.screenshot(path=str(ROOT / f"assistant-{w}.png"))
        page.set_viewport_size({"width": 1152, "height": 640})
        page.emulate_media(color_scheme="dark")
        expect(page.locator("html")).to_have_class("dark")
        expect(page.get_by_label("问题", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(ROOT / "assistant-dark-compact.png"))
        changed = api.put("/providers/" + pa["id"], json={
            "operation_id": str(uuid4()), "library_epoch": b["library_epoch"],
            "expected_revision": "1", "display_name": name + "甲更新", "kind": "mock",
            "endpoint": "", "model": "", "parameters": {}})
        assert changed.is_success, changed.text
        page.goto(origin + "/assistant?account=" + pb["id"])
        expect(page.get_by_label("服务商与模型")).to_have_value(pb["id"])
        page.locator(".conversation-open").filter(has_text=name + "项目讨论").click()
        expect(page.locator(".ai-input-hint")).to_contain_text("这段对话的账号配置已变化")
        page.get_by_label("问题", exact=True).fill("过期配置不能静默继续")
        expect(page.get_by_role("button", name="发送问题", exact=True)).to_be_disabled()
        page.get_by_role("button", name="用当前账号新建对话", exact=True).click()
        page.get_by_role("dialog").get_by_role("button", name="新建对话", exact=True).click()
        expect(page.locator(".conversation-entry")).to_have_count(0)
        page.get_by_label("问题", exact=True).fill("新配置允许新对话")
        expect(page.get_by_role("button", name="发送问题", exact=True)).to_be_enabled()
        assert not errors, errors
        (ROOT / "assistant-browser.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "checks": [
                        "two_account_settings_return",
                        "resume_original_scope_and_account",
                        "followup",
                        "rename_search",
                        "explicit_account_despite_global_change",
                        "dark_compact_layout",
                        "stale_configuration_history_readonly",
                        "selected_conversation_keeps_messages",
                        "ime_and_shift_enter",
                        "account_filter",
                        "unknown_delivery_not_resent",
                        "recover_committed_answer",
                        "switch_while_generating",
                        "save_answer_returns_to_conversation",
                        "desktop_tablet_mobile",
                    ],
                    "history_pagination_exercised": paged,
                    "requests": len(sent),
                    "page_errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        print("assistant browser checks passed", len(sent))
        browser.close()


def check_planner(origin, ROOT):
    c = httpx.Client(base_url=origin, trust_env=False)
    b = c.get("/api/v1/bootstrap").json()["data"]
    c.headers["X-CSRF-Token"] = b["csrf_token"]

    def write(path, **fields):
        r = c.post(
            "/api/v1" + path,
            json={"operation_id": str(uuid4()), "library_epoch": b["library_epoch"], **fields},
        )
        assert r.is_success, r.text
        return r.json()["data"]

    name = "周历-" + uuid4().hex[:5]
    write(
        "/tasks",
        title=name + "跨日事项",
        plan_kind="day",
        plan_start="2026-12-28",
        due_date="2027-01-03",
    )
    write("/tasks", title=name + "仅截止", due_date="2026-12-29")
    goal = write("/tasks", title=name + "周目标", plan_kind="week", plan_start="2026-12-28")
    write("/tasks", title=name + "下周事项", plan_kind="day", plan_start="2027-01-04")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            viewport={"width": 1600, "height": 1000}, locale="zh-CN", timezone_id="Asia/Shanghai"
        )
        page = ctx.new_page()
        page.set_default_timeout(20000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        def search():
            page.get_by_role("searchbox", name="搜索事项", exact=True).fill(name)

        grid = page.get_by_role("group", name="本周安排")
        days = grid.get_by_role("button")

        def show_day(index, date):
            days.nth(index).click()
            detail = page.get_by_label(date + " 事项", exact=True)
            expect(detail).to_be_visible()
            return detail

        page.goto(origin + "/planner?view=week&date=2026-12-31")
        search()
        expect(days).to_have_count(7)
        expect(show_day(0, "2026-12-28")).to_contain_text(name + "跨日事项")
        expect(show_day(6, "2027-01-03")).not_to_contain_text(name + "跨日事项")
        expect(show_day(1, "2026-12-29")).to_contain_text(name + "仅截止")
        expect(page.locator(".plan-goals")).to_contain_text(name + "周目标")
        wed = show_day(2, "2026-12-30")
        wed.get_by_role("button", name="2026-12-30 添加", exact=True).click()
        add = wed.get_by_label("2026-12-30 的新事项", exact=True)
        expect(add).to_be_focused()
        add.fill(name + "周三新增")
        add.press("Enter")
        expect(wed).to_contain_text(name + "周三新增")
        page.get_by_role("button", name=name + "周目标", exact=True).click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("计划", exact=True).select_option("day")
        dialog.get_by_label("安排日期", exact=True).fill("2026-12-31")
        dialog.get_by_label("截止日期", exact=True).fill("2027-01-01")
        save = dialog.get_by_role("button", name="保存事项", exact=True)
        save.click()
        page.get_by_role("button", name="改为日计划", exact=True).click()
        expect(dialog).to_have_count(0)
        expect(show_day(3, "2026-12-31")).to_contain_text(name + "周目标")
        expect(show_day(4, "2027-01-01")).not_to_contain_text(name + "周目标")
        expect(page.locator(".plan-goals")).not_to_contain_text(name + "周目标")
        show_done = page.get_by_label("显示已完成", exact=True)
        show_done.uncheck()
        monday = show_day(0, "2026-12-28")
        complete = monday.get_by_role("button", name="完成" + name + "跨日事项", exact=True)
        complete.click()
        expect(monday).not_to_contain_text(name + "跨日事项")
        show_done.check()
        monday.get_by_role("button", name="撤销完成" + name + "跨日事项", exact=True).click()
        expect(complete).to_be_visible()

        # A second editor must use its own current edit token, as a real device would.
        show_day(3, "2026-12-31").get_by_role("button", name=name + "周目标", exact=True).click()
        title = dialog.get_by_label("标题", exact=True)
        title.fill("未保存的草稿")
        other = browser.new_page(locale="zh-CN")
        other.goto(origin + "/planner?task=" + goal["id"])
        other.get_by_role("dialog").get_by_label("标题", exact=True).fill(name + "他处更新")
        other.get_by_role("button", name="保存事项", exact=True).click()
        expect(other.get_by_role("dialog")).to_have_count(0)
        other.close()
        if save.is_enabled():
            save.click()
        alert = dialog.get_by_role("alert").filter(has_text="草稿仍在")
        expect(alert).to_contain_text(name + "他处更新", timeout=15000)
        expect(title).to_have_value("未保存的草稿")
        expect(save).to_be_disabled()
        dialog.get_by_role("button", name="放弃输入并读取此版本", exact=True).click()
        expect(title).to_have_value(name + "他处更新")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        for width, height in [(1600, 1000), (1024, 768), (390, 844)]:
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            page.screenshot(path=str(ROOT / f"planner-{width}.png"), full_page=True)
        page.set_viewport_size({"width": 1440, "height": 900})
        # A slow week change must not leave the old dates clickable under the new heading.
        plan_read = re.compile(r"/actions/plan\?.*anchor_date=2027-01-")
        pending = []
        page.route(plan_read, lambda route: pending.append(route), times=1)
        with page.expect_request(plan_read):
            page.get_by_role("button", name="下一周", exact=True).click()
        expect(grid).to_have_count(0)
        pending[0].continue_()
        next_week = show_day(0, "2027-01-04")
        expect(next_week).to_contain_text(name + "下周事项")
        expect(next_week).not_to_contain_text(name + "仅截止")
        page.goto(origin + "/planner?view=day&date=2026-12-29")
        search()
        expect(page.get_by_role("button", name=name + "仅截止", exact=True)).to_be_visible()
        assert not errors, errors
        (ROOT / "planner-browser.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "checks": [
                        "seven_day_cross_year",
                        "deadline_only",
                        "daily_quick_add",
                        "goal_reschedule_due",
                        "complete_and_undo_both_dates",
                        "concurrent_edit_protection",
                        "next_week",
                        "day_deadline",
                        "desktop_tablet_mobile",
                    ],
                    "page_errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        print("planner browser checks passed")
        browser.close()


def ensure_test_origin(origin):
    cfg = Config.load()
    assert cfg.mode == "test" and "test" in cfg.root.parts
    assert make_url(cfg.db_url).database.startswith("gulunote_test")
    db = Database(cfg)
    with db.engine.connect() as connection:
        expected_id = db.identity(connection)["id"]
    db.engine.dispose()
    with httpx.Client(trust_env=False) as client:
        actual = client.get(origin + "/api/v1/bootstrap").json()["data"]["library_id"]
    assert actual == expected_id, "Refusing to put fixtures into a different library"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    ensure_test_origin(args.origin)
    args.output.mkdir(parents=True, exist_ok=True)
    expect.set_options(timeout=30000)
    check_assistant(args.origin, args.output)
    check_planner(args.origin, args.output)
