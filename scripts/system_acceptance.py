"""Real browser/API regression checks; run through acceptance_environment.py."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import ipaddress
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from app.core.config import Config
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

cfg = Config.load()
assert cfg.mode == "test" and "test" in cfg.root.parts
evidence = Path(os.getenv("GULUNOTE_EVIDENCE_DIR", str(cfg.root / "evidence")))
evidence.mkdir(parents=True, exist_ok=True)
origin = "http://127.0.0.1:8000"

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
cert = (
    x509.CertificateBuilder()
    .subject_name(name)
    .issuer_name(name)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
    .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
    .add_extension(
        x509.SubjectAlternativeName(
            [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
        ),
        critical=False,
    )
    .sign(key, hashes.SHA256())
)
cert_path, key_path = cfg.root / "runtime/test-cert.pem", cfg.root / "runtime/test-key.pem"
cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
key_path.write_bytes(
    key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
)
key_path.chmod(0o600)
env = {
    **os.environ,
    "GULUNOTE_PORT": "8000",
    "GULUNOTE_ORIGINS": origin + ",https://127.0.0.1:8443",
    "GULUNOTE_TLS_CERT": str(cert_path),
    "GULUNOTE_TLS_KEY": str(key_path),
}
log = open(evidence / "system-server.log", "w")
process = subprocess.Popen(
    [sys.executable, "-m", "app.supervisor.main"], env=env, stdout=log, stderr=log
)
results = {}
try:
    with httpx.Client(base_url=origin, trust_env=False) as api:
        for _ in range(150):
            try:
                boot = api.get("/api/v1/bootstrap").json()["data"]
                break
            except (httpx.HTTPError, KeyError):
                assert process.poll() is None, "Supervisor exited before ready"
                time.sleep(0.1)
        else:
            raise AssertionError("API readiness timeout")
        api.headers["X-CSRF-Token"] = boot["csrf_token"]

        def post(path, **fields):
            r = api.post(
                "/api/v1" + path,
                json={
                    "operation_id": str(uuid4()),
                    "library_epoch": boot["library_epoch"],
                    **fields,
                },
            )
            r.raise_for_status()
            return r.json()["data"]

        def current(nid):
            return api.get("/api/v1/notes/" + nid).json()["data"]

        def wait_body(nid, body):
            for _ in range(180):
                if current(nid)["markdown"] == body:
                    return
                time.sleep(0.1)
            raise AssertionError(f"Server body mismatch: {current(nid)['markdown']!r}")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(origin + "/api/v1/health/live")
            page.evaluate(
                "async () => { await caches.open('gulunote-shell-obsolete'); await caches.open('unrelated-cache'); }"
            )
            page.goto(origin + "/home")
            page.evaluate("navigator.serviceWorker.ready")
            cache_names = page.evaluate("caches.keys()")
            assert "gulunote-shell-obsolete" not in cache_names and "unrelated-cache" in cache_names
            results["service_worker_removes_only_old_application_caches"] = "passed"
            page.get_by_role("button", name="新建笔记", exact=True).first.click()
            page.locator(".cm-content").wait_for()
            nid = page.url.rsplit("/", 1)[-1]
            page.get_by_label("笔记标题").fill("系统闭环验收")
            page.locator(".cm-content").fill("第一版正文")
            wait_body(nid, "第一版正文")
            page.get_by_role("button", name="保存版本", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="留下手动版本")).to_be_visible(
                timeout=15000
            )
            assert api.get(f"/api/v1/notes/{nid}/versions").json()["data"]["items"]
            results["create_autosave_manual_history"] = "passed"

            second_context = browser.new_context()
            other = second_context.new_page()
            other.goto(origin + "/notes/" + nid)
            other.get_by_role("tab", name="Markdown", exact=True).click()
            other.locator(".cm-content").wait_for()
            other.locator(".cm-content").fill("另一设备修改")
            wait_body(nid, "另一设备修改")
            expect(page.locator(".cm-content")).to_have_text("另一设备修改", timeout=15000)
            results["cross_device_incremental_refresh"] = "passed"
            revision = current(nid)["revision"]
            page.wait_for_timeout(8500)
            assert current(nid)["revision"] == revision, (
                "Receiving a remote update must not auto-save it again"
            )
            results["remote_update_does_not_create_save_loop"] = "passed"
            second_context.close()

            page.evaluate("navigator.serviceWorker.ready")
            page.reload()
            page.get_by_role("tab", name="Markdown", exact=True).click()
            page.locator(".cm-content").wait_for()
            context.set_offline(True)
            page.locator(".cm-content").fill("新标签页可恢复的离线草稿")
            page.wait_for_timeout(500)
            page.close()
            page = context.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(origin + "/notes/" + nid)
            page.get_by_role("button", name="恢复此草稿", exact=True).wait_for(timeout=20000)
            page.get_by_role("button", name="恢复此草稿", exact=True).click()
            page.get_by_role("tab", name="Markdown", exact=True).click()
            expect(page.locator(".cm-content")).to_have_text("新标签页可恢复的离线草稿")
            context.set_offline(False)
            wait_body(nid, "新标签页可恢复的离线草稿")
            results["offline_new_tab_draft_recovery"] = "passed"

            page.evaluate(
                """() => {const original=window.fetch;window.fetch=(url,options)=>original(url,options).then(r=>String(url).endsWith('/content')?new Promise(resolve=>setTimeout(()=>resolve(r),1800)):r)}"""
            )
            page.locator(".cm-content").fill("慢响应中的第一稿")
            wait_body(nid, "慢响应中的第一稿")
            page.locator(".cm-content").fill("慢响应返回前继续输入的新稿")
            wait_body(nid, "慢响应返回前继续输入的新稿")
            expect(page.locator(".cm-content")).to_have_text("慢响应返回前继续输入的新稿")
            results["late_save_response_preserves_new_input"] = "passed"

            page.get_by_role("button", name="附件 0", exact=True).click()
            page.get_by_role("dialog").locator('input[type="file"]').set_input_files(
                {"name": "验收附件.txt", "mimeType": "text/plain", "buffer": b"attachment bytes"}
            )
            expect(
                page.get_by_role("dialog").get_by_text("验收附件.txt", exact=True)
            ).to_be_visible(timeout=15000)
            page.get_by_role("button", name="插入正文", exact=True).click()
            current_body = page.locator(".cm-content").inner_text()
            page.locator(".cm-content").fill(
                current_body + "\n\n```mermaid\ngraph TD\nA[输入] --> B[验证]\n```\n"
            )
            page.get_by_role("button", name="保存版本", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="留下手动版本")).to_be_visible(
                timeout=20000
            )
            with page.expect_download(timeout=30000) as download:
                page.get_by_role("button", name="导出 Markdown", exact=True).click()
            target = evidence / "browser-export.zip"
            download.value.save_as(target)
            import zipfile

            with zipfile.ZipFile(target) as z:
                assert any(
                    z.read(n) == b"attachment bytes"
                    for n in z.namelist()
                    if n.startswith("assets/")
                )
            results["browser_attachment_export"] = "passed"

            with page.expect_download(timeout=90000) as download:
                page.get_by_role("button", name="导出 PDF", exact=True).click()
            pdf = evidence / "browser-export.pdf"
            download.value.save_as(pdf)
            assert pdf.read_bytes().startswith(b"%PDF")
            transfer_id = download.value.url.split("/transfers/")[1].split("/")[0]
            print_page = context.new_page()
            print_page.emulate_media(media="print")
            print_page.goto(origin + "/print/transfer/" + transfer_id)
            print_page.locator(".diagram svg").wait_for()
            assert print_page.locator(".diagram svg").bounding_box()["width"] > 60
            print_page.close()
            results["browser_pdf_export"] = "passed"

            post("/providers", display_name="本机模拟服务", kind="mock")
            page.goto(origin + "/settings/ai")
            page.get_by_role("button", name="测试连接", exact=True).click()
            expect(page.get_by_text("连接测试通过。", exact=True)).to_be_visible(timeout=15000)
            results["provider_connection_test_ui"] = "passed"
            page.goto(origin + "/settings/data")
            page.get_by_label("选择便携笔记包").set_input_files(target)
            page.get_by_role("button", name="确认导入", exact=True).click(timeout=15000)
            expect(page.get_by_role("status").filter(has_text="已导入 1 篇")).to_be_visible(
                timeout=20000
            )
            results["portable_import_preview_commit_ui"] = "passed"

            page.goto(origin + "/notes/" + nid)
            page.get_by_role("button", name="附件 1", exact=True).click()
            intercepted = []
            page.route("**/uploads/*/body", lambda route: intercepted.append(route))
            page.get_by_role("dialog").locator('input[type="file"]').set_input_files(
                {"name": "已取消.txt", "mimeType": "text/plain", "buffer": b"cancel this upload"}
            )
            for _ in range(100):
                if intercepted:
                    break
                page.wait_for_timeout(50)
            assert intercepted, "Upload request was not started"
            page.get_by_role("button", name="取消上传", exact=True).click()
            expect(
                page.get_by_role("dialog").get_by_text("已取消.txt：上传已取消", exact=True)
            ).to_be_visible(timeout=10000)
            for blocked_route in intercepted:
                blocked_route.abort()
            page.unroute("**/uploads/*/body")
            from app.infrastructure.db import Database
            from app.modules.assets.schema import uploads
            from sqlalchemy import select

            check_db = Database(cfg)
            with check_db.engine.connect() as connection:
                assert (
                    connection.scalar(
                        select(uploads.c.state).where(
                            uploads.c.note_id == nid,
                            uploads.c.original_name == "已取消.txt",
                        )
                    )
                    == "cancelled"
                )
            check_db.engine.dispose()
            assert len(api.get(f"/api/v1/notes/{nid}/assets").json()["data"]["items"]) == 1
            results["upload_cancel_has_no_visible_attachment"] = "passed"
            before_preview = current(nid)["markdown"]
            page.get_by_role("button", name="只读查看", exact=True).click()
            expect(page.get_by_label("验收附件.txt 只读内容")).to_have_text("attachment bytes")
            assert current(nid)["markdown"] == before_preview
            results["text_attachment_read_only_preview"] = "passed"

            # Copy an image through a real clipboard event, then delete its owner.
            import base64
            import re

            image_bytes = base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
            )
            source = post("/notes", title="图片复制来源")["id"]
            upload = post(
                "/uploads",
                note_id=source,
                category="image",
                file_name="复制图.png",
                declared_mime="image/png",
                expected_bytes=len(image_bytes),
            )["upload_id"]
            response = api.put(
                f"/api/v1/uploads/{upload}/body",
                content=image_bytes,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Library-Epoch": boot["library_epoch"],
                },
            )
            response.raise_for_status()
            source_asset = post(f"/uploads/{upload}/complete")["asset_id"]
            target_note = post("/notes", title="独立图片副本")["id"]
            page.goto(origin + "/notes/" + target_note)
            page.get_by_role("tab", name="Markdown", exact=True).click()
            page.locator(".cm-content").wait_for()
            page.locator(".cm-content").evaluate(
                """(element, text) => {
                const clipboard = new DataTransfer(); clipboard.setData('text/plain', text);
                element.dispatchEvent(new ClipboardEvent('paste', {clipboardData: clipboard, bubbles: true, cancelable: true}));
            }""",
                f"![复制图](asset:{source_asset})",
            )
            expect(page.locator(".cm-content")).to_contain_text("![复制图](asset:", timeout=20000)
            copied_body = page.locator(".cm-content").inner_text().strip()
            copied_asset = re.search(r"asset:([a-f0-9-]{36})", copied_body)[1]
            assert copied_asset != source_asset
            wait_body(target_note, copied_body)
            preview = post("/deletion-previews", target_type="note", target_id=source)
            post("/deletions", preview_token=preview["preview_token"])
            assert api.get(f"/api/v1/assets/{source_asset}/download").status_code == 410
            assert api.get(f"/api/v1/assets/{copied_asset}/download").content == image_bytes
            results["clipboard_image_copy_survives_source_deletion"] = "passed"
            page.get_by_role("tab", name="预览", exact=True).click()
            page.get_by_role("button", name="查看图片：复制图", exact=True).click()
            page.get_by_label("图片缩放", exact=True).fill("200")
            expect(page.get_by_role("dialog")).to_contain_text("缩放：200%")
            assert (
                page.get_by_role("dialog").locator("img").evaluate("image => image.style.width")
                == "2px"
            )
            page.get_by_role("button", name="关闭图片预览", exact=True).click()
            assert current(target_note)["markdown"] == copied_body
            results["image_preview_zoom_preserves_original"] = "passed"

            # Rendering switches must affect only presentation, including safe HTML.
            sample = "# 显示验收\n\n正文[^1]\n\n[^1]: 脚注说明\n\n<div><strong>安全排版</strong><script>window.acceptanceUnsafe=true</script></div>\n\n$x^2$\n"
            reading_note = post("/notes", title="显示设置验收", markdown=sample)["id"]
            page.goto(origin + "/notes/" + reading_note)
            page.get_by_role("tab", name="预览", exact=True).click()
            expect(page.locator(".reading-block strong")).to_have_count(0)
            expect(page.locator(".reading-block [data-footnotes]")).to_have_count(0)
            page.goto(origin + "/settings/editor")
            page.get_by_label("显示脚注", exact=True).check()
            page.get_by_label("预览顶部显示自动目录", exact=True).check()
            page.get_by_label("显示安全的 HTML 排版", exact=True).check()
            page.get_by_role("button", name="保存设置", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="设置已保存")).to_be_visible()
            page.goto(origin + "/notes/" + reading_note)
            page.get_by_role("tab", name="预览", exact=True).click()
            expect(page.locator(".reading-block strong")).to_have_text("安全排版")
            expect(page.locator(".reading-block [data-footnotes]")).to_be_visible()
            expect(page.locator('.reading-block a[href="#user-content-heading-1"]')).to_be_visible()
            assert page.evaluate("window.acceptanceUnsafe") is None
            page.get_by_role("tab", name="富文本", exact=True).click()
            page.locator(".rich-editor").wait_for()
            page.get_by_role("tab", name="编辑", exact=True).click()
            page.wait_for_timeout(3500)
            assert current(reading_note)["markdown"] == sample
            assert current(reading_note)["revision"] == "1"
            results["markdown_options_safe_html_rich_roundtrip"] = "passed"
            editable = post(
                "/notes",
                title="富文本实际编辑",
                markdown="简单段落\n\n```python\nprint('保持代码')\n```\n",
            )["id"]
            page.goto(origin + "/notes/" + editable)
            page.get_by_role("tab", name="富文本", exact=True).click()
            page.get_by_role("textbox", name="富文本内容块", exact=True).fill("真实修改后的段落")
            page.get_by_role("tab", name="分栏", exact=True).click()
            expect(page.locator(".cm-content")).to_contain_text("真实修改后的段落")
            expect(page.locator(".reading-block .hljs-built_in")).to_have_text("print")
            wait_body(editable, "真实修改后的段落\n\n```python\nprint('保持代码')\n```\n")
            assert "```python\nprint('保持代码')\n```" in current(editable)["markdown"]
            results["rich_edit_split_preview_and_code_highlight"] = "passed"

            page.goto(origin + "/search?q=验收附件.txt")
            expect(page.locator(".result-row").first).to_be_visible(timeout=15000)
            results["attachment_filename_search_ui"] = "passed"

            page.goto(origin + "/settings/storage")
            expect(page.get_by_label("服务端存储占用")).to_contain_text("数据库估算")
            page.get_by_label("允许的视频扩展名", exact=False).fill(".mp4, .webm, .mov")
            page.get_by_role("button", name="保存设置", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="附件设置已保存")).to_be_visible()
            assert api.get("/api/v1/settings").json()["data"]["video_extensions"]["value"] == [
                ".mp4",
                ".webm",
                ".mov",
            ]
            page.goto(origin + "/settings/editor")
            page.get_by_label("知识库时区", exact=True).fill("America/Los_Angeles")
            page.get_by_role("button", name="保存设置", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="设置已保存")).to_be_visible()
            page.goto(origin + "/planner")
            expected_date = page.evaluate(
                "new Date().toLocaleDateString('sv-SE', {timeZone:'America/Los_Angeles'})"
            )
            expect(page.get_by_label("查看计划日期")).to_have_value(expected_date)
            results["storage_video_settings_and_library_timezone"] = "passed"

            scope_notes = [
                post("/notes", title=f"范围验证{i}", markdown=f"范围验证内容{i}")["id"]
                for i in range(3)
            ]
            page.goto(origin + "/assistant")
            page.get_by_label("服务商与模型", exact=True).select_option(index=1)
            page.get_by_role("button", name="调整范围", exact=True).click()
            page.get_by_role("combobox", name="问答范围", exact=True).select_option("selected")
            page.get_by_role("checkbox", name=re.compile("^范围验证0")).check()
            page.get_by_role("checkbox", name=re.compile("^范围验证1")).check()
            page.get_by_role("button", name="确认范围", exact=True).click()
            page.get_by_label("问题", exact=True).fill("范围验证")
            with page.expect_request("**/api/v1/ai/questions") as question_request:
                page.get_by_role("button", name="发送问题", exact=True).click()
            assert question_request.value.post_data_json["scope"] == {
                "kind": "selected_notes",
                "note_ids": sorted(scope_notes[:2]),
            }
            expect(page.get_by_text("模拟结果 · 未调用外部模型", exact=True)).to_be_visible(
                timeout=15000
            )
            results["selected_notes_question_scope_mock_answer"] = "passed"
            page.goto(origin + "/notes/" + scope_notes[0])
            page.get_by_role("button", name="AI 分析", exact=True).click()
            page.get_by_role("button", name="确认分析", exact=True).click()
            checkbox = page.get_by_role("dialog").get_by_label("模拟", exact=True)
            expect(checkbox).not_to_be_checked(timeout=15000)
            page.get_by_role("button", name="确认应用所选目录与标签", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            assert current(scope_notes[0])["tags"] == []
            assert current(scope_notes[0])["markdown"] == "范围验证内容0"
            results["reject_ai_tag_suggestions_preserves_note"] = "passed"

            for route in ["/home", "/search?q=新稿", "/planner", "/assistant", "/activity"]:
                page.goto(origin + route)
                page.locator(".content-panel").first.wait_for()
                page.wait_for_timeout(300)
            page.goto(origin + "/notes/" + nid)
            page.locator('.writing-grid[data-mode="read"] .reading-block').wait_for()
            page.screenshot(path=str(evidence / "desktop-editor.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")
            page.screenshot(path=str(evidence / "mobile-editor.png"), full_page=True)
            assert not errors, errors
            results["routes_mobile_viewport_no_console_errors"] = "passed"
            results["real_phone"] = "not_verified"
            results["browser"] = browser.version
            browser.close()
        post("/runtime/lan", action="enable")
        for _ in range(100):
            if api.get("/api/v1/runtime/access").json()["data"]["state"] == "running":
                break
            time.sleep(0.1)
        else:
            raise AssertionError("LAN failed readiness probe")
        with httpx.Client(base_url="https://127.0.0.1:8443", verify=False, trust_env=False) as lan:
            b = lan.get("/api/v1/bootstrap").json()["data"]
            assert b["capabilities"]["management"] is False
            lan.headers["X-CSRF-Token"] = b["csrf_token"]
            assert (
                lan.post(
                    "/api/v1/providers",
                    json={
                        "operation_id": str(uuid4()),
                        "library_epoch": b["library_epoch"],
                        "kind": "mock",
                        "display_name": "LAN must reject",
                    },
                ).status_code
                == 403
            )
            # Hold a synthetic AI request open to verify closing a real TLS/SSE connection.
            from concurrent.futures import ThreadPoolExecutor
            from threading import Event
            from sqlalchemy import update
            from app.modules.ai.schema import requests

            check_db = Database(cfg)
            with check_db.engine.begin() as connection:
                request_id = connection.scalar(select(requests.c.id).limit(1))
                assert request_id
                connection.execute(
                    update(requests).where(requests.c.id == request_id).values(state="generating")
                )
            check_db.engine.dispose()
            streaming = Event()

            def read_stream():
                with httpx.Client(verify=False, trust_env=False, timeout=15) as listener:
                    try:
                        with listener.stream(
                            "GET", f"https://127.0.0.1:8443/api/v1/ai/requests/{request_id}/events"
                        ) as stream:
                            stream.raise_for_status()
                            for line in stream.iter_lines():
                                if line.startswith(": heartbeat"):
                                    streaming.set()
                    except httpx.RemoteProtocolError:
                        pass  # Terminating the listener closes an in-flight chunked response.

            with ThreadPoolExecutor(1) as pool:
                stream_result = pool.submit(read_stream)
                assert streaming.wait(5), "SSE connection did not become active"
                post("/runtime/lan", action="disable")
                stream_result.result(timeout=12)
            for _ in range(100):
                if api.get("/api/v1/runtime/access").json()["data"]["state"] == "disabled":
                    break
                time.sleep(0.1)
            try:
                lan.get("/api/v1/health/live")
            except httpx.HTTPError:
                pass
            else:
                raise AssertionError("Disabled LAN still accepts connections")
            assert api.get("/api/v1/health/ready").status_code == 200
        results["lan_https_enable_disable_management_boundary"] = "passed"
        results["disabling_lan_closes_existing_sse_connection"] = (
            "passed (real TLS connection; held-open AI state is a test fixture)"
        )
    (evidence / "system-acceptance.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2)
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))
finally:
    process.terminate()
    process.wait(timeout=30)
    log.close()
