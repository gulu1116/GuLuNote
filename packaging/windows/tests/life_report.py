"""Exercise a persistent, disposable browser profile on both sides of a service restart."""
import argparse
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright


def run(origin, directory, phase):
    birth = "1988-02-29"
    report = origin + "/reports?tab=time&view=balance"
    profile = directory / "report-browser"
    if phase == "save":
        profile.mkdir(parents=True)
    else:
        assert profile.is_dir()
    errors, leaked = [], []
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, channel="chromium" if sys.platform == "win32" else None,
            headless=True, locale="zh-CN", viewport={"width": 1366, "height": 920},
        )
        try:
            page = context.pages[0]
            page.on("pageerror", lambda e: errors.append(e.name))

            def observe(request):
                if birth in request.url or birth.encode() in (request.post_data_buffer or b""):
                    leaked.append(request.method)

            page.on("request", observe)
            page.goto(report)
            options = page.get_by_role("group", name="时间统计视图")
            settings = options.get_by_role("button", name="人生设置", exact=True)
            balance = options.get_by_role("button", name="人生余额", exact=True)
            dialog = page.get_by_role("dialog", name="人生设置")
            expect(settings).to_be_visible(timeout=20000)
            values = dict(birth=birth, years="87", sleep="7.5", retire="65")
            if phase == "save":
                expect(balance).to_have_count(0)
                settings.click()
                for name, value in values.items():
                    dialog.locator(f'input[name="{name}"]').fill(value)
                dialog.get_by_role("button", name="保存到本机").click()
                expect(balance).to_be_visible()
                page.reload()
            expect(balance).to_have_attribute("aria-pressed", "true", timeout=15000)
            expect(options.get_by_role("button", name="人生曲线")).to_have_count(0)
            expect(page.locator(".life-progress .meter")).to_have_count(4)
            expect(page.locator(".life-curve")).to_be_visible()
            expect(page.locator(".life-overview")).to_contain_text("个百分点")
            settings.click()
            for name, value in values.items():
                expect(dialog.locator(f'input[name="{name}"]')).to_have_value(value)
            if phase == "verify":
                page.keyboard.press("Escape")
                for width in (1366, 820, 390, 320):
                    page.set_viewport_size({"width": width, "height": 920})
                    expect(page.locator(".life-curve")).to_be_visible()
                    assert page.evaluate("""[document.documentElement,document.querySelector('.life-overview')]
                        .every(el => el.scrollWidth <= el.clientWidth + 1)""")
                page.goto(origin + "/reports?tab=time&view=curve")
                expect(balance).to_have_attribute("aria-pressed", "true")
                expect(page.locator(".life-curve")).to_be_visible()
                settings.click()
                dialog.get_by_role("button", name="清空个人设置").click()
                expect(balance).to_have_count(0)
                page.reload()
                expect(settings).to_be_visible()
                expect(balance).to_have_count(0)
                expect(page.locator(".life-curve")).to_have_count(0)
            assert not errors and not leaked
            print("PASS life report", phase, "no page errors, birth date not sent")
        finally:
            context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--phase", choices=("save", "verify"), required=True)
    args = parser.parse_args()
    run(args.origin.rstrip("/"), args.directory, args.phase)
