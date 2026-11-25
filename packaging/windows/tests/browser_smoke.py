"""Exercise the installed UI with synthetic notes, offline drafts and optional real AI."""

import argparse
from contextlib import contextmanager
import json
import sys
import traceback
from pathlib import Path
import time
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect


def run(origin, output, provider=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    records, errors = [], []

    @contextmanager
    def case(name):
        start = time.monotonic()
        value = {"name": name, "passed": False}
        try:
            yield
            value["passed"] = True
        except Exception as error:
            value["error"] = str(error)[:500]
            value["runner_line"] = traceback.extract_tb(error.__traceback__)[-1].lineno
        finally:
            value["seconds"] = round(time.monotonic() - start, 2)
            records.append(value)
            (output / "browser.json").write_text(json.dumps({"cases": records, "page_errors": errors}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(value, ensure_ascii=False), flush=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chromium" if sys.platform == "win32" else None, headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page = context.new_page()
        page.set_default_timeout(20000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        name = "浏览器验收-" + uuid4().hex[:8]
        url = None
        with case("main_routes_render_without_uncaught_errors"):
            for route in ("home", "library", "search", "planner", "knowledge", "assistant", "organize", "settings", "trash"):
                page.goto(origin + "/" + route)
                page.get_by_role("heading", level=1).first.wait_for()
                assert page.get_by_role("heading", level=1).first.inner_text().strip()
            assert not errors
        with case("create_chinese_note_autosave_history_math_and_diagram"):
            page.goto(origin + "/home")
            page.get_by_role("button", name="新建笔记", exact=True).click()
            page.wait_for_url("**/notes/**")
            url = page.url
            page.get_by_label("笔记标题", exact=True).fill(name)
            page.get_by_role("tab", name="Markdown", exact=True).click()
            editor = page.get_by_label("笔记 Markdown 内容", exact=True)
            editor.click()
            page.keyboard.insert_text("# 中文输入与保存\n\n校验值 UI-42。\n\n公式：$a^2+b^2=c^2$\n\n```mermaid\ngraph LR\nA-->B\n```")
            page.get_by_text("已保存到本地服务", exact=True).wait_for()
            page.get_by_role("button", name="创建历史版本", exact=True).click()
            page.get_by_text("已保存，并留下手动版本", exact=True).wait_for()
            page.reload()
            expect(page.get_by_label("笔记标题", exact=True)).to_have_value(name)
            expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("UI-42")
            page.get_by_role("tab", name="预览", exact=True).click()
            page.locator(".katex").first.wait_for()
            page.locator(".diagram svg").first.wait_for()
            page.screenshot(path=str(output / "editor.png"), full_page=True)
        if url:
            with case("offline_draft_survives_reload_and_reconnects"):
                try:
                    page.goto(url)
                    page.get_by_role("tab", name="Markdown", exact=True).click()
                    page.wait_for_function("!!navigator.serviceWorker.controller")
                    context.set_offline(True)
                    page.get_by_label("笔记 Markdown 内容", exact=True).click()
                    page.keyboard.press("Control+End")
                    page.keyboard.insert_text("\n\n离线草稿 OFFLINE-42")
                    page.get_by_text("已保存在此浏览器，等待连接恢复", exact=True).wait_for()
                    page.reload(wait_until="domcontentloaded")
                    page.get_by_role("button", name="恢复此草稿", exact=True).click()
                    expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("OFFLINE-42")
                finally:
                    context.set_offline(False)
                page.reload()
                page.get_by_label("笔记 Markdown 内容", exact=True).wait_for()
                if page.get_by_role("button", name="恢复此草稿", exact=True).is_visible():
                    page.get_by_role("button", name="恢复此草稿", exact=True).click()
                expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("OFFLINE-42", timeout=20000)
                page.get_by_text("已保存到本地服务", exact=True).wait_for()
                page.reload()
                expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("OFFLINE-42")
            with case("trash_and_restore_preserve_the_note"):
                page.goto(url)
                page.get_by_role("button", name="笔记更多操作", exact=True).click()
                page.get_by_role("menuitem", name="移动、标签与删除", exact=True).click()
                page.get_by_role("button", name="删除笔记", exact=True).click()
                page.get_by_role("button", name="确认删除", exact=True).click()
                page.wait_for_url("**/home")
                page.goto(origin + "/trash")
                row = page.locator("article.file-row").filter(has=page.get_by_role("heading", name=name, exact=True))
                row.get_by_role("button", name="恢复", exact=True).click()
                expect(row).to_have_count(0)
                page.goto(url)
                expect(page.get_by_label("笔记标题", exact=True)).to_have_value(name)
                expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("UI-42")
        with case("planner_create_complete_and_edit"):
            page.goto(origin + "/planner")
            task = name + "-待办"
            page.get_by_label("新任务标题", exact=True).fill(task)
            page.get_by_label("新任务标题", exact=True).press("Enter")
            page.get_by_role("button", name="完成" + task, exact=True).click()
            page.get_by_label("显示已完成", exact=True).check()
            page.get_by_role("button", name="撤销完成" + task, exact=True).wait_for()
            page.get_by_role("button", name="编辑" + task, exact=True).click()
            page.get_by_role("button", name="保存事项", exact=True).click()
        if provider:
            with case("real_ai_question_and_clickable_source"):
                page.goto(origin + "/assistant")
                page.get_by_role("button", name="资料与问答设置", exact=True).click()
                page.get_by_label("回答方式", exact=True).select_option("basic")
                page.get_by_role("button", name="完成设置", exact=True).click()
                choice = page.get_by_label("服务商与模型", exact=True)
                page.locator(f"select[aria-label='服务商与模型'] option[value='{provider}']").wait_for(state="attached")
                choice.select_option(provider)
                page.get_by_label("问题", exact=True).fill("导入验收资料里的校验值 GULU-42 是什么？请引用来源。")
                page.get_by_role("button", name="发送问题", exact=True).click()
                answer = page.locator(".conversation-entry").last.locator(".answer-body")
                expect(answer).to_contain_text("GULU-42", timeout=150000)
                answer.locator("button.citation").first.click()
                page.get_by_role("heading", name="来源段落", exact=True).wait_for()
                page.locator("blockquote").last.wait_for()
                assert page.locator("blockquote").last.inner_text().strip()
                page.screenshot(path=str(output / "assistant.png"), full_page=True)
        browser.close()
    passed = all(c["passed"] for c in records) and not errors
    (output / "browser.json").write_text(json.dumps({"complete": True, "passed": passed, "cases": records, "page_errors": errors}, ensure_ascii=False, indent=2), encoding="utf-8")
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider")
    args = parser.parse_args()
    raise SystemExit(0 if run(args.origin.rstrip("/"), args.output, args.provider) else 1)
