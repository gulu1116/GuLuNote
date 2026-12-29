"""End-to-end 0.4 acceptance, restricted to an explicitly isolated test library."""

import argparse
import json
import time
import zipfile
from pathlib import Path
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from workspace_browser import ensure_test_origin, mock_bootstrap


def run(origin, output):
    ensure_test_origin(origin)
    output.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=origin + "/api/v1", trust_env=False, timeout=30)
    boot = mock_bootstrap(api, origin)
    api.headers["X-CSRF-Token"] = boot["csrf_token"]
    suffix = uuid4().hex[:6]
    results = {}

    def post(path, **data):
        r = api.post(
            path,
            json={"operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], **data},
        )
        assert r.is_success, r.text
        return r.json()["data"]

    def poll(fn, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if fn():
                return
            time.sleep(0.15)
        raise AssertionError("condition did not become true")

    def note(nid):
        return api.get("/notes/" + nid).json()["data"]

    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    folder = post("/folders", parent_id=root, name="体验验收-" + suffix)["id"]
    child = post("/folders", parent_id=folder, name="子目录")["id"]
    target = post("/folders", parent_id=root, name="回导验收-" + suffix)["id"]
    source = "# 连续编辑验收\n\n首段保留文字\n\n- 列表甲\n- 列表乙\n\n| 姓名 | 状态 |\n| --- | --- |\n| 测试 | 完成 |\n\n$$\nx^2+y^2\n$$\n\n```mermaid\ngraph TD; A-->B\n```\n\n脚注[^x]\n\n[^x]: 保留脚注\n\n末段保留文字"
    nid = post("/notes", folder_id=folder, title="富文本验收-" + suffix, markdown=source)["id"]
    post("/notes", folder_id=child, title="子目录笔记", markdown="子目录内容")
    trashed = post("/notes", folder_id=folder, title="不应导出", markdown="trash")["id"]
    preview = post(
        "/recycle-previews", target_type="note", target_id=trashed, library_id=boot["library_id"]
    )
    assert preview["expected_revision"] == "1"
    post(
        f"/notes/{trashed}/trash",
        library_id=boot["library_id"],
        expected_revision="1",
        preview_token=preview["preview_token"],
    )
    task = post(
        "/tasks",
        title="唯一日程-" + suffix,
        plan_kind="day",
        plan_start="2031-01-06",
        due_date="2031-01-10",
    )
    for name in ("服务甲", "服务乙"):
        post("/providers", display_name=name + suffix, kind="mock")
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page.set_default_timeout(30000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:

            def directory_action(name):
                page.get_by_role("button", name="目录操作", exact=True).click()
                page.get_by_role("menuitem", name=name, exact=True).click()

            page.goto(origin + "/notes/" + nid)
            page.get_by_role("button", name="收藏笔记", exact=True).click()
            expect(page.get_by_role("button", name="取消收藏", exact=True)).to_have_attribute(
                "aria-pressed", "true"
            )
            poll(lambda: note(nid)["is_favorite"])
            page.goto(origin + "/sections/work/folders/favorites")
            expect(
                page.get_by_role("button", name="富文本验收-" + suffix, exact=False).first
            ).to_be_visible()
            page.goto(origin + "/notes/" + nid)
            page.get_by_role("tab", name="富文本", exact=True).click()
            rich = page.get_by_role("textbox", name="富文本正文", exact=True)
            expect(rich).to_be_visible()
            expect(rich).to_have_count(1)
            assert note(nid)["markdown"] == source
            # Continuous input at the end, toolbar undo and redo, then table editing.
            rich.click()
            page.keyboard.press("Control+End")
            page.keyboard.press("Enter")
            page.keyboard.insert_text("追加验收文字")
            expect(rich).to_contain_text("追加验收文字")
            page.get_by_role("button", name="撤销", exact=True).click()
            expect(rich).not_to_contain_text("追加验收文字")
            page.get_by_role("button", name="重做", exact=True).click()
            expect(rich).to_contain_text("追加验收文字")
            rich.locator("p").filter(has_text="追加验收文字").click()
            page.keyboard.press("Home")
            page.keyboard.press("Shift+End")
            assert page.evaluate("getSelection().toString()") == "追加验收文字"
            page.get_by_role("button", name="加粗", exact=True).click()
            expect(rich.locator("strong").filter(has_text="追加验收文字")).to_be_visible()
            rich.locator("td").first.click()
            page.get_by_role("button", name="增加行", exact=True).click()
            expect(rich.locator("tr")).to_have_count(3)
            page.get_by_role("button", name="笔记更多操作", exact=True).click()
            page.get_by_role("menuitem", name="创建历史版本", exact=True).click()
            poll(lambda: "**追加验收文字**" in note(nid)["markdown"])
            actual = note(nid)["markdown"]
            for keep in ["首段保留文字", "列表甲", "x^2+y^2", "graph TD; A-->B", "[^x]: 保留脚注"]:
                assert keep in actual, keep
            page.screenshot(path=str(output / "rich-editor.png"), full_page=True)
            page.reload()
            page.get_by_role("tab", name="富文本", exact=True).click()
            expect(page.get_by_role("textbox", name="富文本正文")).to_contain_text("追加验收文字")
            results["favorite_rich_roundtrip_undo_redo_table_save_reload"] = "passed"
            print("favorite and rich editor passed", flush=True)

            page.goto(origin + f"/sections/work/folders/{folder}")
            directory_action("导入笔记")
            page.get_by_label("选择要导入的笔记").set_input_files(
                [
                    {
                        "name": "批量甲.md",
                        "mimeType": "text/markdown",
                        "buffer": "# 批量甲\n正文甲".encode(),
                    },
                    {
                        "name": "批量乙.md",
                        "mimeType": "text/markdown",
                        "buffer": "# 批量乙\n正文乙".encode(),
                    },
                ]
            )
            page.get_by_role("button", name="确认导入", exact=True).click()
            expect(page.get_by_role("dialog")).to_contain_text("2 篇已导入")
            page.get_by_role("button", name="完成", exact=True).click()
            expect(page.locator(".note-row").filter(has_text="批量甲")).to_be_visible()
            directory_action("导入笔记")
            page.get_by_label("选择要导入的笔记").set_input_files(
                {
                    "name": "响应丢失重试.md",
                    "mimeType": "text/markdown",
                    "buffer": "重试只导入一次".encode(),
                }
            )
            dropped = []

            def drop_receipt(route):
                response = route.fetch()
                if not dropped:
                    assert response.ok
                    dropped.append(True)
                    route.abort("failed")
                else:
                    route.fulfill(response=response)

            page.route("**/api/v1/imports/markdown", drop_receipt)
            page.get_by_role("button", name="确认导入", exact=True).click()
            expect(page.get_by_role("dialog").get_by_role("alert")).to_be_visible()
            page.get_by_role("button", name="确认导入", exact=True).click()
            expect(page.get_by_role("dialog")).to_contain_text("1 篇已导入")
            page.unroute("**/api/v1/imports/markdown", drop_receipt)
            page.get_by_role("button", name="完成", exact=True).click()
            expect(page.locator(".note-row").filter(has_text="响应丢失重试")).to_have_count(1)
            directory_action("导出目录")
            with page.expect_download(timeout=120000) as download:
                page.get_by_role("button", name="导出目录 ZIP", exact=True).click()
            archive = output / "directory.zip"
            download.value.save_as(archive)
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
                assert {n["title"] for n in manifest["notes"]} == {
                    "富文本验收-" + suffix,
                    "批量甲",
                    "批量乙",
                    "子目录笔记",
                    "响应丢失重试",
                }
                assert next(n for n in manifest["notes"] if n["title"] == "子目录笔记")[
                    "folder"
                ] == ["子目录"]
            page.goto(origin + f"/sections/work/folders/{target}")
            directory_action("导入笔记")
            page.get_by_role("button", name="GuLuNote 笔记包", exact=True).click()
            page.get_by_label("选择便携笔记包").set_input_files(archive)
            expect(page.get_by_role("dialog")).to_contain_text("已核对 5 篇笔记")
            page.get_by_role("button", name="确认导入", exact=True).click()
            expect(
                page.get_by_role("status").filter(has_text="已导入 5 篇，跳过 0 篇")
            ).to_be_visible()
            expect(page.get_by_role("dialog")).not_to_contain_text("已核对 5 篇笔记")
            page.get_by_role("button", name="关闭", exact=True).click()
            expect(page.locator(".note-row").filter(has_text="批量甲")).to_be_visible()
            page.goto(origin + "/notes/" + nid)
            page.get_by_role("button", name="笔记更多操作", exact=True).click()
            with page.expect_download(timeout=120000) as downloaded:
                page.get_by_role("menuitem", name="导出 Markdown", exact=True).click()
            assert downloaded.value.suggested_filename.endswith(".zip")
            page.get_by_role("button", name="笔记更多操作", exact=True).click()
            with page.expect_download(timeout=120000) as pdf:
                page.get_by_role("menuitem", name="导出 PDF", exact=True).click()
            pdf.value.save_as(output / "note.pdf")
            assert (output / "note.pdf").read_bytes().startswith(b"%PDF")
            results["import_lost_receipt_retry_no_duplicates_and_note_pdf"] = "passed"
            page.goto(origin + "/settings/data")
            expect(page.get_by_label("选择要导入的笔记")).to_have_count(0)
            results["directory_bulk_import_export_roundtrip_and_note_export"] = "passed"
            print("directory transfers passed", flush=True)

            page.goto(origin + "/planner?view=week&date=2031-01-06")
            card = page.locator(".planner-item").filter(has_text="唯一日程-" + suffix)
            expect(card).to_have_count(1)
            days = page.get_by_role("group", name="本周安排").get_by_role("button")
            expect(days).to_have_count(7)
            expect(page.get_by_label("2031-01-06 事项", exact=True)).to_contain_text(
                "唯一日程-" + suffix
            )
            expect(card).to_contain_text("截止")
            card.drag_to(days.nth(2))
            poll(
                lambda: next(
                    t
                    for t in api.get("/tasks", params={"q": "唯一日程-" + suffix}).json()["data"][
                        "items"
                    ]
                    if t["id"] == task["id"]
                )["plan_start"]
                == "2031-01-08"
            )
            assert (
                next(
                    t
                    for t in api.get("/tasks", params={"q": "唯一日程-" + suffix}).json()["data"][
                        "items"
                    ]
                    if t["id"] == task["id"]
                )["due_date"]
                == "2031-01-10"
            )
            days.nth(3).click()
            page.get_by_role("button", name="2031-01-09 添加", exact=True).click()
            page.get_by_label("2031-01-09 的新事项").fill("日内新增-" + suffix)
            page.get_by_label("2031-01-09 的新事项").press("Enter")
            expect(page.get_by_label("2031-01-09 事项", exact=True)).to_contain_text(
                "日内新增-" + suffix
            )
            days.nth(2).click()
            page.get_by_label("显示已完成", exact=True).uncheck()
            page.get_by_role("button", name="完成唯一日程-" + suffix, exact=True).click()
            expect(card).to_have_count(0)
            page.get_by_label("显示已完成").check()
            expect(card).to_have_count(1)
            page.reload()
            days.nth(2).click()
            page.get_by_label("显示已完成").check()
            expect(card).to_have_count(1)
            page.screenshot(path=str(output / "week-desktop.png"), full_page=True)
            results["week_unique_placement_drag_preserves_deadline_inline_add_complete_reload"] = (
                "passed"
            )
            print("week planner passed", flush=True)

            page.goto(origin + "/assistant")
            expect(page.locator(".assistant-page")).to_be_visible()
            handle = page.get_by_role("separator", name="调整对话列表宽度", exact=True)
            if not handle.is_visible():
                page.get_by_role("button", name="展开对话列表", exact=True).click()
            before = int(handle.get_attribute("aria-valuenow"))
            handle.focus()
            page.keyboard.press("ArrowRight")
            assert int(handle.get_attribute("aria-valuenow")) == before + 20
            box = handle.bounding_box()
            page.mouse.move(box["x"] + 3, box["y"] + 50)
            page.mouse.down()
            page.mouse.move(box["x"] + 63, box["y"] + 50, steps=8)
            page.mouse.up()
            width = int(handle.get_attribute("aria-valuenow"))
            assert width > before + 20
            page.reload()
            expect(handle).to_have_attribute("aria-valuenow", str(width))
            handle.dblclick()
            expect(handle).to_have_attribute("aria-valuenow", "250")
            page.goto(origin + "/settings/ai")
            expect(page.locator(".service-block")).to_have_count(1)
            buttons = page.locator(".service-picker button")
            assert buttons.count() > 1
            buttons.nth(1).click()
            expect(buttons.nth(1)).to_have_attribute("aria-current", "true")
            expect(page.locator(".service-title h3")).to_have_text(buttons.nth(1).inner_text())
            page.get_by_role("button", name="添加 API 服务", exact=True).click()
            dialog = page.get_by_role("dialog", name="添加 API 服务", exact=True)
            expect(dialog).to_be_visible()
            dialog.get_by_label("服务名称", exact=True).fill("API验收-" + suffix)
            dialog.get_by_label("HTTPS API 地址", exact=True).fill(
                "https://service.example.invalid/v1"
            )
            # Supply only synthetic input, never test a connection to this saved entry.
            dialog.get_by_label("API Key", exact=True).fill(uuid4().hex)
            dialog.get_by_label("模型", exact=True).fill("test-model")
            dialog.get_by_role("button", name="保存服务配置", exact=True).click()
            expect(dialog).to_have_count(0)
            expect(page.locator(".service-block")).to_contain_text("API验收-" + suffix)
            expect(page.get_by_role("button", name="删除配置", exact=True)).not_to_be_visible()
            page.screenshot(path=str(output / "services.png"), full_page=True)
            results["assistant_resize_pointer_keyboard_persistence_and_service_master_detail"] = (
                "passed"
            )
            for route, name in [
                ("/planner?view=week&date=2031-01-06", "week"),
                ("/settings/ai", "services"),
                ("/notes/" + nid, "note"),
                ("/assistant", "assistant"),
            ]:
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(origin + route)
                expect(
                    page.locator(
                        {
                            "week": ".period-grid",
                            "services": ".service-block",
                            "note": ".title-input",
                            "assistant": ".assistant-page",
                        }[name]
                    )
                ).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), name
                page.screenshot(path=str(output / (name + "-mobile.png")), full_page=True)
            results["mobile_390px_no_page_overflow"] = "passed"
            assert not errors, errors
            results["browser_errors"] = errors
        except Exception:
            page.screenshot(path=str(output / "failure.png"), full_page=True)
            raise
        finally:
            (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
            browser.close()
            api.close()
    print("0.4 browser acceptance passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.origin.rstrip("/"), args.output)
