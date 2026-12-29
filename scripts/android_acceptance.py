"""Touch journeys on a disposable Android emulator with an isolated test library."""

import argparse
import json
from contextlib import contextmanager, nullcontext
import os
import subprocess
import time
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright

from workspace_browser import ensure_test_origin


def device(*args):
    return subprocess.check_output(["adb", "shell", *args], text=True, timeout=30).strip()


@contextmanager
def lan_access(origin):
    """Use the test supervisor's published address without a device port forward."""
    with httpx.Client(base_url=origin + "/api/v1", trust_env=False, timeout=10) as client:
        boot = client.get("/bootstrap").json()["data"]
        assert boot["capabilities"]["management"]
        assert client.get("/runtime/access").json()["data"]["state"] == "disabled"
        client.headers["X-CSRF-Token"] = boot["csrf_token"]

        def switch(action, expected):
            client.post("/runtime/lan", json={
                "operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], "action": action,
            }).raise_for_status()
            for _ in range(140):
                status = client.get("/runtime/access").json()["data"]
                if status["state"] == expected:
                    return status
                if status["state"] == "failed":
                    raise RuntimeError(status.get("error"))
                time.sleep(0.2)
            raise TimeoutError(expected)

        try:
            public = switch("enable", "running")["urls"][0]
            ensure_test_origin(public)
            yield public
        finally:
            switch("disable", "disabled")


def check(playwright, origin, cdp, width, height, density, *, lan):
    device("am", "force-stop", "com.android.chrome")
    device("wm", "density", str(density))
    device("wm", "size", f"{width}x{height}")
    device("input", "keyevent", "KEYCODE_WAKEUP")
    device("wm", "dismiss-keyguard")
    # Chrome restores old tabs after a force-stop. Use a distinct URL to identify this launch,
    # and verify the service from the emulator before navigating to the actual app.
    probe = origin + "/api/v1/health/ready?probe=" + uuid4().hex
    started = time.monotonic()
    device("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", probe, "com.android.chrome")
    with httpx.Client(trust_env=False, timeout=2) as client:
        for _ in range(40):
            try:
                tabs = client.get(cdp + "/json/list").raise_for_status().json()
                if any(t["type"] == "page" and t["url"] == probe for t in tabs):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("Android Chrome did not open the requested readiness URL")
    browser = playwright.chromium.connect_over_cdp(cdp)
    context = browser.contexts[0]
    page = next(p for p in context.pages if p.url == probe)
    page.bring_to_front()
    page.wait_for_load_state()
    assert json.loads(page.locator("pre").inner_text())["data"]["ready"]
    print(f"Android readiness OK, {len(context.pages)} tabs, {time.monotonic() - started:.1f}s", flush=True)
    page.set_default_timeout(30000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def button(name):
        return page.get_by_role("button", name=name, exact=True).first

    session = page.context.new_cdp_session(page)

    def tap(locator):
        expect(locator).to_be_enabled()
        locator.scroll_into_view_if_needed()
        rect = locator.bounding_box()
        point = dict(x=rect["x"] + rect["width"] / 2, y=rect["y"] + rect["height"] / 2)
        session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def layout():
        expect(page.locator(".workspace")).to_be_visible()
        assert page.evaluate("""() => [document.documentElement, document.querySelector('.workspace')]
            .every(el => el.scrollWidth <= el.clientWidth + 1)""")

    started = time.monotonic()
    response = page.goto(origin + "/home", wait_until="domcontentloaded")
    assert response and response.ok
    print(f"Android home DOM ready {time.monotonic() - started:.1f}s", flush=True)
    layout()
    page.wait_for_load_state()
    print(f"Android workspace loaded {time.monotonic() - started:.1f}s", flush=True)
    if lan:
        assert page.evaluate("location.origin") == origin
        assert not page.evaluate("window.isSecureContext")
        assert page.evaluate("""async () => {
            const res = await fetch('/api/v1/bootstrap')
            return res.ok && (await res.json()).data.capabilities.management === false
        }""")
        print("PASS Android direct LAN, management disabled", flush=True)
    assert page.evaluate("navigator.maxTouchPoints > 0 && navigator.userAgent.includes('Android')")
    css_width = page.evaluate("innerWidth")
    print("Android Chrome", browser.version, "width", css_width, flush=True)
    assert abs(css_width - width * 160 / density) < 4
    title = "触控验收-" + uuid4().hex[:6]
    tap(button("新建笔记"))
    page.wait_for_url("**/notes/**")
    field = page.get_by_label("笔记标题", exact=True)
    tap(field)
    field.fill(title)
    body = page.get_by_label("笔记 Markdown 内容", exact=True)
    tap(body)
    # Android Chrome 可能在触摸事件返回之后才把输入焦点从标题移到编辑器。
    expect(body).to_be_focused()
    page.keyboard.insert_text("手机与平板写入测试")
    expect(body).to_contain_text("手机与平板写入测试")
    expect(field).to_have_value(title)
    try:
        device("wm", "user-rotation", "lock", "1")
        page.wait_for_function("innerWidth > innerHeight")
        layout()
        expect(field).to_have_value(title)
    finally:
        device("wm", "user-rotation", "lock", "0")
    page.wait_for_function("w => Math.abs(innerWidth - w) < 4", arg=css_width)
    expect(page.get_by_text("已保存到本地服务", exact=True)).to_be_visible(timeout=30000)
    page.reload()
    expect(field).to_have_value(title)
    preview = page.locator('.writing-grid[data-mode="read"] .reading-block')
    expect(preview).to_be_visible()
    expect(preview).to_contain_text("手机与平板写入测试")
    layout()
    page.goto(origin + "/home")
    recent = page.locator(".notes-panel [data-note-id]").filter(has_text=title).first
    expect(recent).to_be_visible()
    expect(page.locator(".home-board")).not_to_contain_text("待整理笔记")
    tap(recent)
    expect(field).to_have_value(title)
    expect(preview).to_be_visible()
    tap(page.get_by_role("tab", name="Markdown", exact=True))
    expect(page.locator(".cm-content").first).to_be_visible()
    expect(page.get_by_label("笔记 Markdown 内容", exact=True)).to_contain_text("手机与平板写入测试")
    print("PASS blank editor, default preview on reload and reopen, back to Markdown", css_width, flush=True)
    layout()
    page.goto(origin + "/planner")
    entry = page.get_by_label("新任务标题", exact=True)
    tap(entry)
    entry.fill(title)
    tap(button("添加"))
    tap(button("完成" + title))
    tap(button("撤销完成" + title))
    expect(button("完成" + title)).to_be_visible()
    layout()
    page.goto(origin + "/reports?tab=task")
    expect(page.locator(".report-details")).to_be_visible()
    tap(page.locator("button.kpi:enabled").last)
    expect(page.locator("button.kpi[aria-pressed=true]")).to_have_count(1)
    layout()
    page.goto(origin + "/reports?tab=time&view=balance")
    tap(button("人生设置"))
    dialog = page.get_by_role("dialog", name="人生设置")
    dialog.locator("input[name=birth]").fill("1988-02-29")
    tap(dialog.get_by_role("button", name="保存到本机"))
    expect(page.locator(".life-curve")).to_be_visible()
    page.reload()
    expect(button("人生余额")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("button", name="人生曲线", exact=True)).to_have_count(0)
    expect(page.locator(".life-overview")).to_contain_text("个百分点")
    layout()
    tap(button("人生设置"))
    expect(dialog.locator("input[name=birth]")).to_have_value("1988-02-29")
    tap(dialog.get_by_role("button", name="清空个人设置"))
    expect(page.locator(".life-curve")).to_have_count(0)
    print(f"PASS life report, save, reload and clear {css_width}", flush=True)
    if lan:
        page.goto(origin + "/settings/connection")
        expect(button("关闭局域网访问")).to_be_disabled()
        expect(page.get_by_role("link", name=origin, exact=True)).to_be_visible()
        expect(page.locator(".lan-address svg").first).to_have_css("stroke", "none")
    else:
        page.goto(origin + "/settings/storage")
        limit = page.locator(".settings-content input[type=number]")
        original = limit.input_value()
        updated = str(int(original) + 1)
        for value in (updated, original):
            limit.fill(value)
            tap(button("保存设置"))
            expect(page.get_by_role("dialog")).to_contain_text(value + " MiB")
            tap(button("确认保存"))
            expect(page.get_by_text("设置已保存", exact=True)).to_be_visible()
            page.reload()
            expect(limit).to_have_value(value)
    layout()
    assert not errors, errors
    browser.close()
    print("PASS rotation, save, reload, reopen from home, complete, undo, reports and",
          "LAN settings" if lan else "storage", css_width, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--cdp", required=True)
    parser.add_argument("--lan", action="store_true", help="Use a private IP from the LAN switch")
    args = parser.parse_args()
    if os.environ.get("GULUNOTE_MODE") != "test" or device("getprop", "ro.kernel.qemu") != "1":
        raise SystemExit("Requires a disposable test emulator")
    ensure_test_origin(args.origin)
    expect.set_options(timeout=30000)
    access = lan_access(args.origin) if args.lan else nullcontext(args.origin)
    with access as origin, sync_playwright() as pw:
        for profile in [(1080, 2340, 440), (1600, 2400, 320)]:
            check(pw, origin, args.cdp, *profile, lan=args.lan)
