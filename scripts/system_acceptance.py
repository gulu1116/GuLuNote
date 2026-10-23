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
            page.goto(origin + "/home")
            page.get_by_role("button", name="新建笔记", exact=True).first.click()
            page.locator(".cm-content").wait_for()
            nid = page.url.rsplit("/", 1)[-1]
            page.get_by_label("笔记标题").fill("系统闭环验收")
            page.locator(".cm-content").fill("第一版正文")
            wait_body(nid, "第一版正文")
            page.get_by_role("button", name="手动保存", exact=True).click()
            expect(page.get_by_role("status").filter(has_text="留下手动版本")).to_be_visible(
                timeout=15000
            )
            assert api.get(f"/api/v1/notes/{nid}/versions").json()["data"]["items"]
            results["create_autosave_manual_history"] = "passed"

            second_context = browser.new_context()
            other = second_context.new_page()
            other.goto(origin + "/notes/" + nid)
            other.locator(".cm-content").wait_for()
            other.locator(".cm-content").fill("另一设备修改")
            wait_body(nid, "另一设备修改")
            expect(page.locator(".cm-content")).to_have_text("另一设备修改", timeout=15000)
            results["cross_device_incremental_refresh"] = "passed"
            second_context.close()

            page.evaluate("navigator.serviceWorker.ready")
            page.reload()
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
            page.get_by_role("button", name="手动保存", exact=True).click()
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
            expect(page.get_by_text("连接测试成功（仅发送测试文字）", exact=True)).to_be_visible(
                timeout=15000
            )
            results["provider_connection_test_ui"] = "passed"
            page.goto(origin + "/settings/data")
            page.get_by_label("选择便携笔记包").set_input_files(target)
            page.get_by_role("button", name="确认导入", exact=True).click(timeout=15000)
            expect(page.get_by_role("status").filter(has_text="已导入 1 篇")).to_be_visible(
                timeout=20000
            )
            results["portable_import_preview_commit_ui"] = "passed"

            for route in ["/home", "/search?q=新稿", "/planner", "/assistant", "/activity"]:
                page.goto(origin + route)
                page.locator(".content-panel").first.wait_for()
                page.wait_for_timeout(300)
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(origin + "/notes/" + nid)
            page.locator(".cm-content").wait_for()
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
            post("/runtime/lan", action="disable")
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
    (evidence / "system-acceptance.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2)
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))
finally:
    process.terminate()
    process.wait(timeout=30)
    log.close()
