"""Real HTTP LAN lifecycle and browser checks; use only an isolated test library."""

import argparse
import json
import time
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import httpx
from playwright.sync_api import sync_playwright, expect
from sqlalchemy import select, update
from app.core.config import Config
from app.infrastructure.db import Database
from app.modules.ai.schema import requests
from workspace_browser import ensure_test_origin


def check_browser(local, lan_origin, output):
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1100, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(lan_origin + "/inbox")
        expect(page.get_by_role("button", name="新建笔记", exact=True).first).to_be_visible()
        assert page.evaluate("isSecureContext") is False
        assert page.evaluate("typeof crypto.randomUUID") == "undefined"
        page.get_by_role("button", name="新建笔记", exact=True).first.click()
        expect(page.get_by_label("笔记标题", exact=True)).to_be_visible()
        page.get_by_label("笔记标题", exact=True).fill("HTTP局域网验收")
        page.get_by_role("tab", name="富文本", exact=True).click()
        rich = page.get_by_role("textbox", name="富文本正文", exact=True)
        rich.fill("无需证书的局域网输入")
        page.get_by_role("button", name="笔记更多操作", exact=True).click()
        page.get_by_role("menuitem", name="创建历史版本", exact=True).click()
        nid = page.url.rsplit("/", 1)[1]
        for _ in range(100):
            if local.get("/notes/" + nid).json()["data"]["markdown"] == "无需证书的局域网输入":
                break
            time.sleep(0.1)
        else:
            raise AssertionError("HTTP write did not persist")
        page.reload()
        expect(page.locator('.writing-grid[data-mode="read"] .reading-block')).to_contain_text(
            "无需证书的局域网输入"
        )
        page.goto(lan_origin + "/settings/connection")
        expect(page.get_by_role("button", name="关闭局域网访问", exact=True)).to_be_disabled()
        expect(page.get_by_role("link", name=lan_origin, exact=True)).to_be_visible()
        expect(page.locator(".lan-address svg").first).to_have_css("stroke", "none")
        page.get_by_role("button", name="复制地址", exact=True).first.click()
        assert not errors, errors
        page.screenshot(path=str(output / "lan-http-browser.png"), full_page=True)
        browser.close()
    return errors


def check_lan(local, boot, lan_origin, *, headers=None, output=None):
    """Verify the advertised HTTP listener with a synthetic AI request."""

    def toggle(action):
        r = local.post(
            "/runtime/lan",
            json={
                "operation_id": str(uuid4()),
                "library_epoch": boot["library_epoch"],
                "action": action,
            },
        )
        r.raise_for_status()
        for _ in range(250):
            s = local.get("/runtime/access").json()["data"]
            if s["state"] == "failed":
                raise AssertionError(s)
            if s["state"] == ("running" if action == "enable" else "disabled"):
                return s
            time.sleep(0.1)
        raise AssertionError("LAN did not reach requested state")

    try:
        status = toggle("enable")
        advertised = headers["Origin"] if headers else lan_origin
        assert advertised in status["urls"]
        with httpx.Client(
            base_url=lan_origin + "/api/v1", headers=headers, trust_env=False
        ) as remote:
            b = remote.get("/bootstrap").json()["data"]
            assert (
                b["library_id"] == boot["library_id"] and b["capabilities"]["management"] is False
            )
            remote.headers["x-csrf-token"] = b["csrf_token"]
            remote.headers["origin"] = advertised
            for path, data in [
                ("/runtime/lan", {"action": "disable"}),
                ("/providers", {"kind": "mock", "display_name": "forbidden"}),
            ]:
                assert (
                    remote.post(
                        path,
                        json={
                            "operation_id": str(uuid4()),
                            "library_epoch": b["library_epoch"],
                            **data,
                        },
                    ).status_code
                    == 403
                )
            assert (
                remote.get(
                    "/bootstrap",
                    headers={
                        "Host": "127.0.0.1:8029",
                        "X-Forwarded-For": "127.0.0.1",
                        "X-Forwarded-Host": "localhost",
                    },
                ).status_code
                == 403
            )
        errors = check_browser(local, lan_origin, output) if output is not None else []
        # Hold one synthetic request open so disabling is tested against an existing SSE connection too.
        db = Database(Config.load())
        with db.engine.begin() as c:
            old = c.execute(select(requests.c.id, requests.c.state).limit(1)).mappings().first()
            assert old, "seed a synthetic AI request before LAN acceptance"
            c.execute(update(requests).where(requests.c.id == old["id"]).values(state="generating"))
        started = Event()

        def consume():
            with httpx.Client(headers=headers, trust_env=False, timeout=15) as client:
                try:
                    with client.stream(
                        "GET", lan_origin + f"/api/v1/ai/requests/{old['id']}/events"
                    ) as stream:
                        stream.raise_for_status()
                        for line in stream.iter_lines():
                            if line.startswith(": heartbeat"):
                                started.set()
                except httpx.RemoteProtocolError:
                    pass

        try:
            with ThreadPoolExecutor(1) as pool:
                stream = pool.submit(consume)
                assert started.wait(8), "SSE heartbeat not observed"
                toggle("disable")
                stream.result(timeout=12)
        finally:
            with db.engine.begin() as c:
                c.execute(
                    update(requests).where(requests.c.id == old["id"]).values(state=old["state"])
                )
            db.engine.dispose()
        try:
            httpx.get(
                lan_origin + "/api/v1/health/live", headers=headers, trust_env=False, timeout=2
            )
        except httpx.HTTPError:
            pass
        else:
            raise AssertionError("disabled LAN still accepts requests")
        assert local.get("/health/ready").is_success
        return errors
    finally:
        if local.get("/runtime/access").json()["data"]["state"] != "disabled":
            toggle("disable")


def run(origin, lan_origin, output):
    ensure_test_origin(origin)
    output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=origin + "/api/v1", trust_env=False, timeout=15) as local:
        boot = local.get("/bootstrap").json()["data"]
        local.headers["x-csrf-token"] = boot["csrf_token"]
        errors = check_lan(local, boot, lan_origin, output=output)
    results = {}
    results["http_insecure_context_uuid_write_save_reload_copy_and_management_boundary"] = "passed"
    results["disable_terminates_existing_stream_and_new_connections_local_remains_ready"] = "passed"
    results["page_errors"] = errors
    (output / "lan-http-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("LAN HTTP browser, management boundary and disable checks passed", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--origin", required=True)
    p.add_argument("--lan-origin", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    run(a.origin.rstrip("/"), a.lan_origin.rstrip("/"), a.output)
