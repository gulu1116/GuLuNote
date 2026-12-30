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
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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
bridge = None
if phase == "codex":
    from usability_codex_fixture import start, Account

    bridge, socket = start(cfg.root)
    env["GULUNOTE_CODEX_SOCKET"] = str(socket)
results = {}
log = (out / "server.log").open("w")
server = subprocess.Popen(
    [sys.executable, "-m", "app.supervisor.main"], env=env, stdout=log, stderr=log
)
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
            response = api.post(
                "/api/v1" + path,
                json={
                    "operation_id": str(uuid4()),
                    "library_epoch": boot["library_epoch"],
                    **fields,
                },
            )
            assert response.is_success, response.text
            return response.json()["data"]

        note = post("/notes", title="验收笔记", markdown="第一段\n\n第二段\n\n第三段")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(
                viewport={"width": 1366, "height": 768}, service_workers="block"
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def visit(path):
                page.goto(origin + path, wait_until="domcontentloaded")
                expect(page.locator(".sidebar-foot")).to_contain_text("服务已连接")
                page.evaluate("document.fonts.ready")

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def enable_ai():
                visit("/settings/ai")
                if not boot["capabilities"]["ai"]:
                    button("开启 AI 调用").click()
                    button("确认保存").click()
                    expect(button("登录 Codex")).to_be_visible()
                updated = api.get("/api/v1/bootstrap").json()["data"]
                api.headers["X-Feature-Version"] = updated["capabilities"]["feature_state"]["version"]

            def verify_provider(name):
                button("验证并开始提问").click()
                page.wait_for_url("**/assistant**", timeout=40000)
                providers = api.get("/api/v1/providers").json()["data"]["items"]
                selected = next(p for p in providers if p["display_name"] == name)
                assert selected["verified"] and selected["agent_verified"]
                expect(page.get_by_label("服务商与模型", exact=True)).to_have_value(selected["id"])
                button("问答设置").click()
                page.get_by_label("回答方式", exact=True).select_option("agent")
                button("完成设置").click()

            def send(question):
                page.get_by_label("问题", exact=True).fill(question)
                button("发送问题").click()

            if phase == "layout":
                for width, height in [
                    (1024, 640),
                    (1280, 720),
                    (1366, 768),
                    (1920, 1080),
                    (2560, 1440),
                ]:
                    page.set_viewport_size({"width": width, "height": height})
                    visit("/home")
                    dims = page.evaluate("""() => ({w:innerWidth,h:innerHeight,sw:document.documentElement.scrollWidth,
                      sh:document.documentElement.scrollHeight,shell:document.querySelector('.shell').getBoundingClientRect().width})""")
                    assert dims["sw"] <= width and dims["sh"] <= height + 1, dims
                    assert dims["shell"] == width
                    assert page.locator(".hero").count() == 0
                    results[f"desktop_{width}x{height}"] = dims
                page.set_viewport_size({"width": 1366, "height": 768})
                handle = page.get_by_role("separator", name="调整导航宽度", exact=True)
                before = page.locator(".sidebar").bounding_box()["width"]
                box = handle.bounding_box()
                page.mouse.move(box["x"] + 3, box["y"] + 80)
                page.mouse.down()
                page.mouse.move(box["x"] + 83, box["y"] + 80, steps=10)
                page.mouse.up()
                after = page.locator(".sidebar").bounding_box()["width"]
                assert after > before + 60
                page.reload()
                expect(page.locator(".sidebar-foot")).to_contain_text("服务已连接")
                assert abs(page.locator(".sidebar").bounding_box()["width"] - after) < 2
                handle.focus()
                page.keyboard.press("Home")
                assert page.locator(".sidebar").bounding_box()["width"] == 180
                page.get_by_role("button", name="收起导航", exact=True).click()
                expect(page.get_by_role("button", name="展开导航", exact=True)).to_be_visible()
                page.get_by_role("button", name="展开导航", exact=True).click()
                results["navigation_mouse_keyboard_persistence_collapse"] = "passed"
                visit("/notes/" + note["id"])
                page.get_by_role("tab", name="分栏", exact=True).click()
                expect(page.locator(".writing-grid")).to_have_attribute("data-mode", "split")
                page.set_viewport_size({"width": 640, "height": 640})
                expect(page.get_by_role("tab", name="Markdown", exact=True)).to_have_attribute(
                    "aria-selected", "true"
                )
                expect(page.locator(".source-block")).to_be_visible()
                results["split_resize_keeps_editing_and_truthful_mode"] = "passed"
                page.screenshot(path=str(out / "compact-editor.png"))
            if phase == "organize":
                visit("/sections/work/folders/root")
                page.get_by_role("button", name="新建文件夹", exact=True).click()
                expect(page.get_by_label("新文件夹名称", exact=True)).to_be_focused()
                assert page.get_by_role("dialog").count() == 0
                page.get_by_label("新文件夹名称", exact=True).fill("项目资料")
                page.get_by_label("新文件夹名称", exact=True).press("Enter")
                page.wait_for_url("**/folders/*")
                expect(page.get_by_role("heading", name="项目资料", exact=True)).to_be_visible()
                parent = page.url.rsplit("/", 1)[-1]
                page.get_by_role("button", name="新建文件夹", exact=True).click()
                page.get_by_label("新文件夹名称", exact=True).fill("子目录")
                page.get_by_label("新文件夹名称", exact=True).press("Enter")
                expect(page.get_by_role("heading", name="子目录", exact=True)).to_be_visible()
                child = page.url.rsplit("/", 1)[-1]
                actual = api.get("/api/v1/folders/" + parent + "/children").json()["data"]["items"]
                assert any(f["id"] == child and f["name"] == "子目录" for f in actual)
                page.get_by_role("button", name="折叠项目资料", exact=True).click()
                expect(
                    page.locator(".folder-tree-line").get_by_role(
                        "button", name="子目录", exact=True
                    )
                ).not_to_be_visible()
                page.get_by_role("button", name="展开项目资料", exact=True).click()
                page.get_by_role("button", name="文件夹操作子目录", exact=True).click()
                page.get_by_role("menuitem", name="重命名", exact=True).click()
                page.get_by_label("重命名文件夹", exact=True).fill("修改后的子目录")
                page.get_by_label("重命名文件夹", exact=True).press("Enter")
                expect(
                    page.get_by_role("heading", name="修改后的子目录", exact=True)
                ).to_be_visible()
                page.get_by_role("button", name="新建笔记", exact=True).last.click()
                expect(page.locator(".cm-content")).to_be_visible()
                nid = page.url.rsplit("/", 1)[-1]
                page.get_by_role("button", name="新建笔记", exact=True).first.click()
                button("保留笔记").click()
                page.wait_for_url(lambda u: u.rsplit("/", 1)[-1] != nid)
                expect(page.locator(".cm-content")).to_be_visible()
                created = api.get("/api/v1/notes/" + page.url.rsplit("/", 1)[-1]).json()["data"]
                assert created["folder_id"] == child
                page.reload()
                expect(page.locator(".editor-folders")).to_be_visible()
                page.get_by_role(
                    "button", name="工作 / 项目资料 / 修改后的子目录", exact=True
                ).click()
                button("保留笔记").click()
                expect(
                    page.get_by_role("heading", name="修改后的子目录", exact=True)
                ).to_be_visible()
                # The list and tree are separate drag sources. Both must retain the
                # revision displayed when the drag started.
                row = page.locator(f'.note-row[data-note-id="{nid}"]')
                root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
                note_url = "/api/v1/notes/" + nid
                original_note = api.get(note_url).json()["data"]
                with page.expect_response(lambda r: r.url.endswith(note_url + "/metadata")) as move:
                    row.drag_to(page.get_by_title("查看分区全部笔记；拖放到此处可移到分区根目录"))
                assert move.value.ok
                expect(row).to_have_count(0)
                assert api.get(note_url).json()["data"]["folder_id"] == root
                with page.expect_response(lambda r: r.url.endswith(note_url + "/metadata")) as back:
                    page.locator(f'.tree-row[data-note-id="{nid}"]').drag_to(
                        page.locator(f'.tree-row[data-folder-id="{child}"]')
                    )
                assert back.value.ok
                expect(row).to_be_visible()
                returned = api.get(note_url).json()["data"]
                for field in ("title", "markdown", "folder_id", "tags", "is_favorite", "is_pinned"):
                    assert returned[field] == original_note[field]
                assert int(returned["revision"]) == int(original_note["revision"]) + 2
                results["list_and_tree_drag_round_trip"] = "passed"
                visit("/sections/work/folders/" + parent)
                expect(
                    page.locator(".child-folders").get_by_role("button", name="修改后的子目录")
                ).to_be_visible()
                page.get_by_role("button", name="文件夹操作修改后的子目录", exact=True).click()
                page.get_by_role("menuitem", name="移动到…", exact=True).click()
                page.get_by_role("button", name="分区根目录", exact=True).click()
                page.get_by_role("button", name="移动到此处", exact=True).click()
                button("移动").last.click()
                expect(page.get_by_role("dialog")).not_to_be_visible()
                assert any(
                    f["id"] == child
                    for f in api.get("/api/v1/folders/" + root + "/children").json()["data"][
                        "items"
                    ]
                )
                results["inline_folder_creation_rename_collapse_move_children_and_note_context"] = (
                    "passed"
                )
                visit("/notes/" + note["id"])
                reference = post("/notes", title="引用目标", markdown="参考原文")
                page.reload()
                page.get_by_role("tab", name="Markdown", exact=True).click()
                expect(page.locator(".cm-content")).to_be_visible()
                original = "第一段\n\n第二段\n\n第三段"
                for position in [0, 2, len(original)]:
                    page.locator(".cm-content").fill(original)
                    page.locator(".cm-content").press("Control+Home")
                    for _ in range(position):
                        page.locator(".cm-content").press("ArrowRight")
                    page.get_by_role("button", name="内部引用", exact=True).click()
                    page.locator("dialog select").select_option(reference["id"])
                    page.get_by_role("button", name="插入引用", exact=True).click()
                    token = "[引用目标](note:" + reference["id"] + ")"
                    expected_body = original[:position] + token + original[position:]
                    page.wait_for_function(
                        "body=>[...document.querySelectorAll('.cm-content .cm-line')].map(e=>e.textContent).join('\\n')===body",
                        arg=expected_body,
                    )
                    for _ in range(80):
                        saved = api.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"]
                        if saved == expected_body:
                            break
                        time.sleep(0.1)
                    assert saved == expected_body
                results["source_insert_at_start_middle_end"] = "passed"
                page.get_by_role("button", name="笔记更多操作", exact=True).click()
                page.get_by_role("menuitem", name="移动、标签与删除", exact=True).click()
                page.get_by_label("添加标签", exact=True).fill("验收标签")
                page.get_by_label("添加标签", exact=True).press("Enter")
                expect(
                    page.get_by_role("button", name="移除标签验收标签", exact=True)
                ).to_be_visible()
                page.get_by_role("button", name="保存更改", exact=True).click()
                expect(page.get_by_role("dialog")).not_to_be_visible()
                assert "验收标签" in api.get("/api/v1/notes/" + note["id"]).json()["data"]["tags"]
                results["tag_chips_persist_to_server"] = "passed"
                page.get_by_role("button", name="内部引用", exact=True).click()
                handle = page.get_by_role(
                    "separator", name="调整内部引用与反向引用面板宽度", exact=True
                )
                handle.hover()
                before = page.get_by_role("dialog").bounding_box()["width"]
                box = handle.bounding_box()
                page.mouse.move(box["x"] + 3, box["y"] + 120)
                page.mouse.down()
                page.mouse.move(box["x"] - 77, box["y"] + 120, steps=10)
                page.mouse.up()
                page.wait_for_function(
                    "old => document.querySelector('dialog[open]').getBoundingClientRect().width > old + 50",
                    arg=before,
                )
                page.get_by_role("button", name="关闭内部引用与反向引用", exact=True).click()
                results["editor_side_panel_drag_resize"] = "passed"
                visit("/search?q=第二段")
                button("筛选与排序").click()
                page.get_by_label("搜索范围", exact=True).select_option("inbox")
                page.get_by_label("排序", exact=True).select_option("time")
                expect(page.locator(".result-row").first).to_be_visible()
                expect(page.locator(".result-row").first.locator("p")).to_contain_text("第二段")
                page.locator(".result-row").first.click()
                expect(page.locator(".cm-content")).to_be_visible()
                page.go_back()
                expect(page.get_by_label("搜索范围", exact=True)).to_have_value("inbox")
                expect(page.get_by_label("排序", exact=True)).to_have_value("time")
                results["search_filters_back_and_actual_matching_snippet"] = "passed"
                page.screenshot(path=str(out / "search-return.png"))
            if phase == "planner":
                today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                yesterday = (today - timedelta(days=1)).isoformat()
                monday = (today - timedelta(days=today.weekday())).isoformat()
                old = post(
                    "/tasks",
                    title="昨天未完成",
                    plan_kind="day",
                    plan_start=yesterday,
                    due_date=yesterday,
                )
                post(
                    "/tasks",
                    title="周目标今天到期",
                    plan_kind="week",
                    plan_start=monday,
                    due_date=today.isoformat(),
                )
                post("/tasks", title="尚未安排", plan_kind="none")
                visit("/planner?view=day")
                expect(page.get_by_role("button", name="昨天未完成", exact=True)).to_be_visible()
                expect(
                    page.get_by_role("button", name="周目标今天到期", exact=True)
                ).to_be_visible()
                page.get_by_label("新任务标题", exact=True).fill("快速记录")
                page.get_by_label("新任务标题", exact=True).press("Enter")
                expect(page.get_by_role("button", name="快速记录", exact=True)).to_be_visible()
                assert page.get_by_role("dialog").count() == 0
                page.get_by_role("button", name="完成快速记录", exact=True).click()
                expect(button("撤销完成快速记录")).to_be_visible()
                page.get_by_role("searchbox", name="搜索事项", exact=True).fill("不存在的词")
                expect(page.locator(".planner-item")).to_have_count(0)
                page.get_by_role("searchbox", name="搜索事项", exact=True).fill("")
                page.get_by_label("切换清单", exact=True).select_option(label="未安排")
                expect(page.get_by_role("button", name="尚未安排", exact=True)).to_be_visible()
                expect(
                    page.get_by_role("button", name="周目标今天到期", exact=True)
                ).not_to_be_visible()
                page.locator(".planner-nav button").filter(has=page.get_by_text("今天", exact=True)).click()
                page.get_by_label("切换清单", exact=True).select_option(label="指定日")
                future = (today + timedelta(days=5)).isoformat()
                page.get_by_label("查看计划日期", exact=True).fill(future)
                expect(page.get_by_label("查看计划日期", exact=True)).to_have_value(future)
                expect(page.locator(".plan-date-nav h2")).to_contain_text(str(int(future[-2:])) + "日")
                page.get_by_role("button", name="回到今天", exact=True).click()
                expect(page.locator(".plan-date-nav h2")).to_contain_text("今天")
                actual = api.get("/api/v1/tasks").json()["data"]["items"]
                previous = next(t for t in actual if t["id"] == old["id"])
                assert previous["plan_start"] == yesterday and previous["due_date"] == yesterday
                results[
                    "quick_add_complete_search_date_navigation_overdue_no_rescheduling"
                ] = "passed"
                page.screenshot(path=str(out / "planner.png"))
            if phase == "ai":
                from usability_ai_fixture import SyntheticModel

                model = SyntheticModel()
                enable_ai()
                visit("/assistant")
                page.get_by_label("问题", exact=True).fill("未连接时不能发送")
                expect(page.get_by_role("button", name="发送问题", exact=True)).to_be_disabled()
                visit("/settings/ai")
                button("添加 API 服务").click()
                expect(page.get_by_label("HTTPS API 地址", exact=True)).to_be_visible()
                page.get_by_label("服务名称", exact=True).fill("验收服务")
                page.get_by_label("HTTPS API 地址", exact=True).fill(
                    model.url + "/chat/completions"
                )
                page.get_by_label("API Key", exact=True).fill("synthetic-acceptance-only")
                page.get_by_role("checkbox", name="允许在所选笔记中分步检索").check()
                button("保存服务配置").click()
                button("读取模型列表").click()
                provider = api.get("/api/v1/providers").json()["data"]["items"][0]
                assert provider["endpoint"] == model.url
                page.get_by_label("选择模型 验收服务", exact=True).select_option("synthetic-agent")
                verify_provider("验收服务")
                # A Stop click can switch the same DOM button back to submit
                # before its default action. Hold the preview, so no model runs.
                with context.new_page() as probe:
                    preview = "**/api/v1/ai/scope-preview"
                    held = []
                    probe.route(preview, lambda route: held.append(route))
                    probe.goto(origin + "/assistant?notes=" + note["id"])
                    draft = probe.get_by_label("问题", exact=True)
                    draft.fill("预览返回前停止")
                    try:
                        with probe.expect_request(preview):
                            probe.get_by_role("button", name="发送问题", exact=True).click()
                        probe.get_by_role("button", name="停止回答", exact=True).click()
                        entries = probe.locator(".conversation-entry")
                        expect(entries).to_have_count(1)
                        expect(entries).to_contain_text("已停止")
                        expect(draft).to_have_value("预览返回前停止")
                        assert len(held) == 1
                    finally:
                        for route in held:
                            route.abort("aborted")
                results["stop_pending_preview_without_resubmitting"] = "passed"

                send("第一问：验收笔记写了什么？")
                expect(page.get_by_role("heading", name="资料回答", exact=True)).to_be_visible(
                    timeout=25000
                )
                assert page.locator(".conversation-entry").count() == 1
                expect(page.get_by_role("dialog", name="核对本次发送")).to_have_count(0)
                expect(page.locator("button.citation:visible")).to_have_count(0)
                page.locator(".answer-sources summary").first.click()
                page.locator("button.citation").first.click()
                expect(page.get_by_role("dialog")).to_contain_text("第一段")
                page.get_by_role("button", name="关闭来源段落", exact=True).click()
                model.fail_next = True
                send("第二问：应该失败")
                expect(page.locator(".conversation-entry")).to_have_count(2, timeout=20000)
                expect(
                    page.locator(".conversation-entry").nth(1).get_by_role("alert")
                ).to_be_visible(timeout=20000)
                assert (
                    page.locator(".conversation-entry").nth(1).locator(".answer-body").count() == 0
                )
                expect(page.locator(".conversation-entry").first).to_contain_text("第一问")
                visit("/home")
                visit("/assistant")
                expect(page.locator(".conversation-entry")).to_have_count(2)
                page.reload()
                expect(page.get_by_role("heading", name="资料回答", exact=True)).to_be_visible()
                study = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "study")
                folder = post("/folders", parent_id=study, name="研究资料")
                post("/notes", title="验收研究资料", markdown="可检索的验收资料。", folder_id=folder["id"])
                page.reload()
                expect(page.get_by_role("heading", name="资料回答", exact=True)).to_be_visible()
                button("问答设置").click()
                button("调整范围").click()
                page.get_by_role("dialog").get_by_role("button", name="研究资料", exact=True).click()
                button("关闭问答范围").click()
                expect(page.locator(".assistant-scope")).to_contain_text("全部笔记")
                button("问答设置").click()
                button("调整范围").click()
                page.get_by_role("dialog").get_by_role("button", name="研究资料", exact=True).click()
                button("确认范围").click()
                expect(page.locator(".assistant-scope")).to_contain_text("学习 / 研究资料")
                expect(page.locator(".conversation-entry")).to_have_count(0)
                model.slow_next = True
                before_cancel = model.calls
                send("第三问：停止生成")
                for _ in range(100):
                    if model.calls > before_cancel:
                        break
                    time.sleep(.05)
                assert model.calls > before_cancel
                button("停止回答").click()
                expect(page.locator(".conversation-entry")).to_have_count(1)
                expect(page.locator(".conversation-entry").last).to_contain_text("已停止")
                page.reload()
                expect(page.locator(".conversation-entry")).to_have_count(1)
                expect(page.locator(".conversation-entry").last).to_contain_text("已停止")
                history = page.locator("button.conversation-open").filter(has_text="第一问")
                expect(history).to_contain_text("2 轮")
                history.click()
                expect(page.locator(".conversation-entry")).to_have_count(2)
                expect(page.locator(".conversation-entry").first).to_contain_text("第一问")
                results["api_setup_models_connection_and_synthetic_knowledge_probe"] = "passed"
                results["multi_turn_failure_pairing_history_reload_citation_and_scope_metadata"] = (
                    "passed"
                )
                results["scope_cancel_and_stopped_question_survive_reload"] = "passed"
                page.screenshot(path=str(out / "ai-history.png"))

                def open_analysis():
                    button("笔记更多操作").click()
                    page.get_by_role("menuitem", name="AI 归类", exact=True).click()

                visit("/notes/" + note["id"])
                open_analysis()
                page.get_by_label("分析方式", exact=True).select_option("agent")
                expect(page.get_by_text("正文和候选目录路径", exact=False)).to_be_visible()
                button("确认分析").click()
                expect(button("正在分析").or_(page.locator(".analysis-result")).first).to_be_visible(timeout=25000)
                expect(page.get_by_role("dialog", name="核对本次发送")).to_have_count(0)
                page.locator("summary").filter(has_text="摘要与依据").click()
                expect(page.locator(".analysis-result")).to_be_visible(timeout=25000)
                calls = model.calls
                button("关闭笔记助手").click()
                open_analysis()
                page.locator("summary").filter(has_text="摘要与依据").click()
                expect(page.locator(".analysis-result")).to_be_visible()
                assert model.calls == calls
                button("关闭笔记助手").click()
                page.reload()
                expect(page.locator('.writing-grid[data-mode="read"] .reading-block')).to_be_visible()
                open_analysis()
                page.locator("summary").filter(has_text="摘要与依据").click()
                expect(page.locator(".analysis-result")).to_be_visible()
                assert model.calls == calls
                results["analysis_reopen_and_reload_without_repeated_model_call"] = "passed"
                model.close()
            if phase == "codex":
                context.route(
                    "https://auth.openai.com/**",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="<p>Simulated official consent page</p>",
                    ),
                )
                enable_ai()
                for cancel in (True, False):
                    Account.auto_auth = not cancel
                    button("登录 Codex").click()
                    with page.expect_popup() as popup:
                        button("继续登录").click()
                    popup.value.wait_for_url("https://auth.openai.com/**")
                    popup.value.close()
                    if cancel:
                        button("取消登录").click()
                        expect(button("登录 Codex")).to_be_visible()
                expect(page.get_by_label("账号模型")).to_have_value("synthetic-codex", timeout=20000)
                verify_provider("Codex 账号 1")
                send("验收内容")
                expect(page.locator(".answer-body")).to_contain_text("Codex 合成回答", timeout=20000)
                visit("/settings/ai")
                button("退出账号").click()
                page.get_by_role("dialog").get_by_role("button", name="退出账号", exact=True).click()
                expect(button("登录 Codex")).to_be_visible()
                providers = api.get("/api/v1/providers").json()["data"]["items"]
                assert not providers[0]["verified"] and not providers[0]["agent_verified"]
                results[
                    "codex_browser_ui_cancel_simulated_consent_auto_model_tests_question_logout"
                ] = "passed with simulated consent/model"
                page.screenshot(path=str(out / "codex.png"))
            if phase == "common":
                # A tab opened before a new build may request a retired editor chunk.
                retired = []
                def retire_chunk(route):
                    retired.append(True)
                    route.fulfill(status=404, body="retired")

                page.route("**/assets/Editor-*.js", retire_chunk, times=1)
                visit("/home")
                expect(page.locator(".home-inbox")).to_have_count(0)
                page.locator(".notes-panel [data-note-id]").first.click()
                expect(page.locator('.writing-grid[data-mode="read"] .reading-block')).to_contain_text("第一段", timeout=20000)
                assert len(retired) == 1
                assert "/notes/" + note["id"] in page.url
                expect(page.get_by_text("Unexpected Application Error!", exact=True)).to_have_count(0)
                results["retired_editor_chunk_recovers_at_the_same_note"] = "passed"

                visit("/settings/appearance")
                assert page.get_by_role("dialog").count() == 0
                assert page.get_by_label("玻璃透明度").count() == 0
                page.get_by_label("明暗模式", exact=True).select_option("dark")
                page.wait_for_function(
                    "document.body.classList.contains('dark') && document.body.classList.contains('paper')"
                )
                page.get_by_label("明暗模式", exact=True).select_option("light")
                page.get_by_label("阅读字号", exact=True).fill("19")
                page.get_by_role("button", name="AI 服务", exact=True).click()
                button("继续编辑").click()
                assert "/settings/appearance" in page.url
                can_leave = "window.dispatchEvent(new Event('beforeunload', { cancelable: true }))"
                assert not page.evaluate(can_leave)
                page.get_by_role("button", name="保存阅读设置", exact=True).click()
                expect(page.get_by_role("status").filter(has_text="阅读设置已保存")).to_be_visible()
                assert page.evaluate(can_leave)
                size = page.get_by_label("阅读字号", exact=True)
                size.fill("20")
                button("编辑与保存").click()
                button("放弃更改").click()
                page.wait_for_url("**/settings/editor")
                # The route can update before the old form unmounts. A second
                # navigation must no longer trigger its native unload guard.
                unexpected = []

                def on_dialog(dialog):
                    unexpected.append(dialog.type)
                    dialog.accept()

                page.on("dialog", on_dialog)
                visit("/settings/appearance")
                page.remove_listener("dialog", on_dialog)
                assert not unexpected
                expect(size).to_have_value("19")
                button("备份与恢复").click()
                expect(page.locator(".backup-guide")).to_contain_text("stop app")
                assert page.get_by_role("heading", name="恢复浏览器备份", exact=True).count() == 0
                visit("/notes/" + note["id"])
                page.get_by_role("tab", name="分栏", exact=True).click()
                handle = page.get_by_role("separator", name="调整编辑与预览宽度", exact=True)
                handle.scroll_into_view_if_needed()
                box = handle.bounding_box()
                before = page.locator(".reading-block").bounding_box()["width"]
                page.mouse.move(box["x"] + 3, box["y"] + 50)
                page.mouse.down()
                page.mouse.move(box["x"] - 67, box["y"] + 50, steps=10)
                page.mouse.up()
                assert page.locator(".reading-block").bounding_box()["width"] > before + 40
                reference = post("/notes", title="富文本引用目标", markdown="参考资料")
                page.reload()
                expect(page.locator('.writing-grid[data-mode="read"] .reading-block')).to_be_visible()
                page.get_by_role("tab", name="富文本", exact=True).click()
                block = page.get_by_role("textbox", name="富文本正文", exact=True).first
                block.fill("abcdef")
                block.evaluate(
                    """el=>{const text=el.querySelector('p').firstChild;const range=document.createRange();range.setStart(text,5);range.collapse(true);const selection=getSelection();selection.removeAllRanges();selection.addRange(range);document.dispatchEvent(new Event('selectionchange'));}"""
                )
                page.evaluate(
                    "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))"
                )
                assert page.evaluate("getSelection().anchorOffset") == 5
                page.get_by_role("button", name="内部引用", exact=True).click()
                page.locator("dialog select").select_option(reference["id"])
                page.get_by_role("button", name="插入引用", exact=True).click()
                expected = "abcde[富文本引用目标](note:" + reference["id"] + ")f"
                for _ in range(90):
                    body = api.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"]
                    if body.startswith(expected):
                        break
                    time.sleep(0.1)
                assert body.startswith(expected), body
                enable_ai()
                post("/providers", display_name="任务入口测试", kind="mock")
                provider = api.get("/api/v1/providers").json()["data"]["items"][0]
                post(
                    "/providers/" + provider["id"] + "/test", expected_revision=provider["revision"]
                )
                page.get_by_role("button", name="后台任务", exact=True).click()
                expect(
                    page.get_by_role("heading", name="连接测试：任务入口测试", exact=True)
                ).to_be_visible(timeout=15000)
                expect(page.locator(".file-row").filter(has_text="任务入口测试")).to_contain_text(
                    "已完成", timeout=20000
                )
                visit("/planner")
                page.get_by_label("切换清单", exact=True).select_option(label="指定日")
                expect(page.get_by_label("查看计划日期", exact=True)).to_be_visible()
                for width in [320, 390, 768, 1024, 1366, 2560]:
                    page.set_viewport_size({"width": width, "height": 800})
                    page.goto(origin + "/settings/ai")
                    expect(page.get_by_role("heading", name="AI 服务", exact=True)).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
                results[
                    "reading_settings_unsaved_guard_backup_guide_and_no_inapplicable_restore"
                ] = "passed"
                results["split_handle_and_rich_insert_use_current_selection"] = "passed"
                results["jobs_load_and_update_automatically_with_friendly_labels"] = "passed"
                results["mobile_and_desktop_settings_widths"] = "passed"
                page.screenshot(path=str(out / "settings.png"))
            assert not errors, errors
            browser.close()
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False))
finally:
    if bridge:
        bridge.shutdown()
        bridge.server_close()
        bridge.manager.close()
    server.terminate()
    try:
        server.wait(timeout=20)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
    log.close()
