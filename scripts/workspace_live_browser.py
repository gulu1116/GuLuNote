"""Opt-in real-model browser acceptance using synthetic notes in a test library.

Run with two already authorized Codex provider IDs; never accepts credentials.
"""
import argparse
import json
from pathlib import Path
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from workspace_browser import ensure_test_origin


def run(origin, providers, output):
    ensure_test_origin(origin)
    output.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=origin + "/api/v1", trust_env=False)
    boot = api.get("/bootstrap").json()["data"]
    api.headers["X-CSRF-Token"] = boot["csrf_token"]
    name = "双账号验收-" + uuid4().hex[:8]
    r = api.post("/notes", json={"operation_id": str(uuid4()), "library_epoch": boot["library_epoch"],
        "title": name, "markdown": "这份双账号验收记录的校验值是 ACCOUNT-7391。结论：必须先校验再覆盖。"})
    r.raise_for_status()
    questions, sent, errors = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page.set_default_timeout(30000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: sent.append(req.post_data_json)
                if req.method == "POST" and req.url.endswith("/ai/questions") else None)

        def ask(question, provider):
            count = page.locator(".answer-body").count()
            page.get_by_label("问题", exact=True).fill(question)
            page.get_by_role("button", name="发送问题", exact=True).click()
            expect(page.locator(".answer-body")).to_have_count(count + 1, timeout=180000)
            answer = page.locator(".answer-body").last
            expect(answer).to_contain_text("ACCOUNT-7391")
            assert sent[-1]["provider_id"] == provider
            answer.locator("button.citation").first.click()
            expect(page.get_by_role("dialog")).to_contain_text("ACCOUNT-7391")
            page.get_by_role("button", name="关闭来源段落", exact=True).click()
            questions.append({"provider_id": provider, "mode": sent[-1]["mode"], "cited": True})

        first_question = name + "：记录的校验值是什么？"
        for index, provider in enumerate(providers):
            configured = next(v for v in api.get("/providers").json()["data"]["items"] if v["id"] == provider)
            page.goto(origin + "/settings/ai")
            page.locator(".provider-list button").filter(has_text=configured["display_name"]).click()
            card = page.locator(".provider-card").filter(has=page.get_by_role("heading", name=configured["display_name"], exact=True))
            expect(card).to_be_visible()
            setup = card.get_by_role("button", name="检查并开始提问", exact=True)
            if setup.is_visible():
                setup.click()
            else:
                card.get_by_role("button", name="开始提问", exact=True).click()
            page.wait_for_url("**/assistant", timeout=300000)
            expect(page.get_by_label("服务商与模型")).to_have_value(provider)
            expect(page.locator(".conversation-entry")).to_have_count(0)
            expect(page.locator(".assistant-scope")).to_contain_text("全知识库")
            ask(first_question if index == 0 else name + "：请核对校验值。", provider)
            page.get_by_role("button", name="资料与问答设置", exact=True).click()
            page.get_by_label("回答方式", exact=True).select_option("agent")
            page.get_by_role("button", name="完成设置", exact=True).click()
            expect(page.locator(".conversation-entry")).to_have_count(0)
            ask(name + "：请搜索并读取这份记录，再引用校验值和覆盖限制。", provider)
            assert sent[-1]["mode"] == "agent"
            page.screenshot(path=str(output / f"account-{index + 1}-agent.png"))
            print("real browser account", index + 1, "basic/agent/citations passed", flush=True)
        page.get_by_role("button", name=first_question + " 自由提问 · 1 轮", exact=True).click()
        expect(page.get_by_label("服务商与模型")).to_have_value(providers[0])
        expect(page.locator(".answer-body")).to_have_count(1)
        ask("请再次确认这份记录的校验值。", providers[0])
        assert sent[-1].get("session_id") and sent[-1]["mode"] == "basic"
        page.reload()
        expect(page.locator(".answer-body")).to_have_count(2)
        expect(page.get_by_label("服务商与模型")).to_have_value(providers[0])
        assert not errors, errors
        (output / "real-browser.json").write_text(json.dumps({"passed": True,
            "questions": questions, "history_account_followup_reload": True,
            "page_errors": errors}, ensure_ascii=False, indent=2))
        browser.close()
    api.close()
    print("real multi-account browser checks passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--providers", nargs=2, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.origin.rstrip("/"), args.providers, args.output)
