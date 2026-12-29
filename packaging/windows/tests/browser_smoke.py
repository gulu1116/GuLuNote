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
            editor = page.get_by_label("笔记 Markdown 内容", exact=True)
            expect(editor).to_be_visible()
            editor.click()
            page.keyboard.insert_text("# 中文输入与保存\n\n校验值 UI-42。\n\n公式：$a^2+b^2=c^2$\n\n```mermaid\ngraph LR\nA-->B\n```")
            page.get_by_text("已保存到本地服务", exact=True).wait_for()
            page.get_by_role("button", name="笔记更多操作", exact=True).click()
            page.get_by_role("menuitem", name="创建历史版本", exact=True).click()
            page.get_by_text("已保存，并留下手动版本", exact=True).wait_for()
            page.reload()
            expect(page.get_by_label("笔记标题", exact=True)).to_have_value(name)
            preview = page.locator('.writing-grid[data-mode="read"] .reading-block')
            expect(preview).to_be_visible()
            expect(preview).to_contain_text("UI-42")
            expect(editor).to_be_hidden()
            page.locator(".katex").first.wait_for()
            page.locator(".diagram svg").first.wait_for()
            page.screenshot(path=str(output / "editor.png"), full_page=True)
            page.goto(origin + "/home")
            page.locator(".notes-panel [data-note-id]").filter(has_text=name).first.click()
            expect(page.get_by_label("笔记标题", exact=True)).to_have_value(name)
            expect(preview).to_be_visible()
            page.get_by_role("tab", name="Markdown", exact=True).click()
            expect(editor).to_be_visible()
            expect(editor).to_contain_text("UI-42")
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
                    page.get_by_text("有本机修改，等待核对", exact=True).wait_for()
                    page.reload(wait_until="domcontentloaded")
                    local = page.locator(".inline-note pre").first
                    expect(local).to_contain_text("OFFLINE-42")
                finally:
                    context.set_offline(False)
                # 联网后等待原笔记的服务端回读，避免把缓存中的草稿当成同步成功。
                page.wait_for_function(
                    """async id => {
                        const response = await fetch('/api/v1/notes/' + encodeURIComponent(id));
                        if (!response.ok) return false;
                        const {data} = await response.json();
                        return data.markdown.includes('OFFLINE-42');
                    }""",
                    arg=url.split("?")[0].rsplit("/", 1)[-1], polling=500, timeout=20000,
                )
                expect(preview).to_contain_text("OFFLINE-42")
                expect(page.get_by_text("请核对本机与服务版本", exact=True)).to_have_count(0)
                page.reload()
                expect(preview).to_contain_text("OFFLINE-42")
            with case("restore_once_preserving_offline_version"):
                def history():
                    button = page.get_by_role("button", name="版本历史", exact=True)
                    if button.is_visible():
                        button.click()
                    else:
                        page.get_by_role("button", name="笔记更多操作", exact=True).click()
                        page.get_by_role("menuitem", name="版本历史", exact=True).click()

                history()
                page.locator(".history-row", has_text="手动保存").first.click()
                page.get_by_role("button", name="恢复此版本", exact=True).click()
                with page.expect_response(lambda r: r.url.endswith("/restore") and r.request.method == "POST") as restore:
                    page.get_by_role("button", name="确认恢复", exact=True).click()
                assert restore.value.ok
                page.get_by_role("dialog", name="历史版本").wait_for(state="hidden")
                expect(page.get_by_label("笔记 Markdown 内容", exact=True)).not_to_contain_text("OFFLINE-42")
                history()
                page.locator(".history-row", has_text="恢复前保护").first.click()
                expect(page.locator(".version-preview")).to_contain_text("OFFLINE-42")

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
                page.get_by_role("button", name="确认恢复", exact=True).click()
                expect(row).to_have_count(0)
                page.goto(url)
                expect(page.get_by_label("笔记标题", exact=True)).to_have_value(name)
                expect(preview).to_contain_text("UI-42")
        with case("planner_create_complete_and_edit"):
            page.goto(origin + "/planner")
            task = name + "-待办"
            quick = page.get_by_label("新任务标题", exact=True)
            quick.fill(task)
            quick.press("Enter")
            expect(quick).to_have_value("")
            # A populated library can put the new task on a later page.
            search = page.get_by_placeholder("搜索事项", exact=True)
            search.fill(name)
            page.get_by_role("button", name="完成" + task, exact=True).click()
            page.get_by_role("button", name="撤销完成" + task, exact=True).wait_for()
            page.get_by_role("button", name=task, exact=True).click()
            updated = task + "已修改"
            page.get_by_role("dialog").get_by_label("标题", exact=True).fill(updated)
            page.get_by_role("button", name="保存事项", exact=True).click()
            item = page.get_by_role("button", name=updated, exact=True)
            item.wait_for()
            task_id = item.evaluate("button => button.closest('[data-task-id]').dataset.taskId")
        with case("task_link_closes_after_escape_and_save"):
            target = origin + "/planner?task=" + task_id
            dialog = page.get_by_role("dialog")
            title = dialog.get_by_label("标题", exact=True)
            for save in (False, True):
                page.goto(target)
                expect(title).to_have_value(updated)
                if save:
                    updated += "（链接编辑）"
                    title.fill(updated)
                    dialog.get_by_role("button", name="保存事项", exact=True).click()
                else:
                    page.keyboard.press("Escape")
                page.wait_for_url(origin + "/planner")
                search.fill(name)
                expect(page.get_by_role("button", name=updated, exact=True)).to_be_visible()
                expect(dialog).to_have_count(0)
        with case("reading_settings_cancel_navigation_save_twice_and_reload"):
            page.goto(origin + "/settings/appearance")
            size = page.get_by_label("阅读字号", exact=True)
            navigate = page.get_by_role("button", name="编辑与保存", exact=True)
            size.fill("19")
            navigate.click()
            page.get_by_role("button", name="继续编辑", exact=True).click()
            expect(size).to_have_value("19")
            for value in ("19", "20"):
                size.fill(value)
                page.get_by_role("button", name="保存阅读设置", exact=True).click()
                expect(size).to_be_enabled()
                expect(page.get_by_text("阅读设置已保存", exact=True)).to_be_visible()
                if value == "19":
                    expect(page.get_by_text("阅读设置已保存", exact=True)).to_be_hidden(timeout=10000)
            navigate.click()
            page.wait_for_url("**/settings/editor")
            page.get_by_role("button", name="阅读与显示", exact=True).click()
            page.wait_for_url("**/settings/appearance")
            page.reload()
            expect(size).to_have_value("20")
        if provider:
            with case("real_ai_question_and_clickable_source"):
                page.goto(origin + "/assistant")
                page.get_by_role("button", name="问答设置", exact=True).click()
                page.get_by_label("回答方式", exact=True).select_option("basic")
                page.get_by_role("button", name="完成设置", exact=True).click()
                choice = page.get_by_label("服务商与模型", exact=True)
                page.locator(f"select[aria-label='服务商与模型'] option[value='{provider}']").wait_for(state="attached")
                choice.select_option(provider)
                page.get_by_label("问题", exact=True).fill("导入验收资料里的校验值 GULU-42 是什么？请引用来源。")
                page.get_by_role("button", name="发送问题", exact=True).click()
                answer = page.locator(".conversation-entry").last.locator(".answer-body")
                expect(answer).to_contain_text("GULU-42", timeout=150000)
                expect(page.get_by_role("dialog", name="核对本次发送")).to_have_count(0)
                expect(answer.locator("button.citation:visible")).to_have_count(0)
                answer.locator(".answer-sources summary").first.click()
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
