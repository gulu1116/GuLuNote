"""Real browser/API/MySQL with synthetic model responses and simulated account consent."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4
import httpx
from playwright.sync_api import sync_playwright, expect
from app.core.config import Config
from app.codex_bridge.server import Handler as BridgeHandler, UnixServer, Manager
from app.codex_bridge.protocol import BridgeError, CodexProcess

cfg = Config.load()
assert cfg.mode == "test" and "test" in cfg.root.parts
evidence = Path(os.environ["GULUNOTE_EVIDENCE_DIR"])
evidence.mkdir(parents=True, exist_ok=True)
captured = []


def model(messages):
    captured.append(messages)
    if "连接测试" in messages[0]["content"]:
        return {"answer": "ok", "citations": []}
    tools = [m for m in messages if m["role"] == "user" and m["content"].startswith("工具结果")]
    if not tools:
        return {"action": "search_notes", "query": "上传"}
    if len(tools) == 1:
        found = json.loads(tools[0]["content"].split("：", 1)[1])["items"][0]
        return {"action": "read_note", "note_id": found["note_id"], "query": "校验"}
    return {
        "action": "final",
        "result": {"answer": "先校验校验和，再重新上传。", "citations": ["E1"]},
    }


class ModelHTTP(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer synthetic-browser-only"
        body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(model(data["messages"]), ensure_ascii=False)
                        }
                    }
                ]
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AccountFixture(CodexProcess):
    def __init__(self, directory):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.login_lock = threading.RLock()
        self.closed = False
        self.login = None
        self.authenticated = False
        self.polls = 0
        self.turn_lock = threading.Lock()

    def status(self):
        if self.login and self.login["state"] == "pending":
            self.polls += 1
            if self.polls >= 3:
                self.authenticated = True
                self.login["state"] = "completed"
        return {
            "authenticated": self.authenticated,
            "login": self.login,
            "account": {"email": "synthetic@example.invalid"} if self.authenticated else None,
        }

    def start_login(self, operation):
        self.login = {
            "state": "pending",
            "userCode": "SYNTHETIC-ONLY",
            "verificationUrl": "https://auth.openai.com/codex/device",
        }
        self.polls = 0
        return self.login

    def cancel_login(self):
        self.login = None
        return {}

    def logout(self):
        self.authenticated, self.login = False, None
        return {"authenticated": False}

    def rpc(self, method, params):
        assert method == "model/list"
        return {
            "data": [
                {
                    "id": "synthetic-codex",
                    "model": "synthetic-codex",
                    "displayName": "Synthetic",
                    "isDefault": True,
                }
            ]
        }

    def answer(self, selected, messages, cancelled):
        if not self.authenticated:
            raise BridgeError("PROVIDER_AUTH_REQUIRED")
        return model(messages)

    def close(self):
        self.closed = True


http = ThreadingHTTPServer(("127.0.0.1", 0), ModelHTTP)
threading.Thread(target=http.serve_forever, daemon=True).start()
socket = cfg.root / "runtime/agent-fixture.sock"
socket.unlink(missing_ok=True)
bridge = UnixServer(str(socket), BridgeHandler)
bridge.manager = Manager(cfg.root / "synthetic-auth", factory=AccountFixture)
threading.Thread(target=bridge.serve_forever, daemon=True).start()
origin = "http://127.0.0.1:8014"
env = {
    **os.environ,
    "GULUNOTE_PORT": "8014",
    "GULUNOTE_ORIGINS": origin,
    "GULUNOTE_CODEX_SOCKET": str(socket),
}
log = (evidence / "agent-server.log").open("w")
server = subprocess.Popen(
    [sys.executable, "-m", "app.supervisor.main"], env=env, stdout=log, stderr=log
)
try:
    with httpx.Client(base_url=origin, trust_env=False) as api:
        for _ in range(200):
            try:
                boot = api.get("/api/v1/bootstrap").json()["data"]
                break
            except (httpx.HTTPError, KeyError):
                assert server.poll() is None
                time.sleep(0.1)
        api.headers["X-CSRF-Token"] = boot["csrf_token"]

        def post(path, **data):
            r = api.post(
                "/api/v1" + path,
                json={"operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], **data},
            )
            r.raise_for_status()
            return r.json()["data"]

        note = post("/notes", title="上传说明", markdown="先校验校验和，再重新上传。")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(origin + "/settings")
            page.get_by_role("button", name="AI 服务").click()
            page.get_by_label("服务名称", exact=True).fill("API Agent 验收")
            page.get_by_label("HTTPS API 地址", exact=True).fill(
                f"http://127.0.0.1:{http.server_port}/v1"
            )
            page.get_by_label("模型", exact=True).fill("synthetic-model")
            page.get_by_label("API Key", exact=False).fill("synthetic-browser-only")
            page.get_by_role("button", name="保存服务配置", exact=True).click()
            expect(page.get_by_text("配置已保存，请单独执行连接测试", exact=True)).to_be_visible()
            provider = api.get("/api/v1/providers").json()["data"]["items"][0]
            assert provider["parameters_json"]["agent_mode"] and provider["key_configured"]
            api_row = page.locator(".file-row").filter(has_text="API Agent 验收")
            api_row.get_by_role("button", name="测试连接", exact=True).click()
            expect(api_row.get_by_text("当前配置连接测试通过", exact=True)).to_be_visible(
                timeout=20000
            )
            page.goto(origin + "/assistant")
            page.get_by_label("服务商与模型").select_option(provider["id"])
            page.get_by_placeholder("继续提问，或换一个值得细想的问题…").fill("该怎么处理？")
            page.get_by_role("button", name="发送问题", exact=True).click()
            expect(
                page.get_by_text("知识库 Agent 已完成 2 次资料查阅。", exact=True)
            ).to_be_visible(timeout=20000)
            expect(page.get_by_text("先校验校验和，再重新上传。", exact=True).first).to_be_visible()
            assert (
                api.get("/api/v1/notes/" + note["id"]).json()["data"]["markdown"]
                == "先校验校验和，再重新上传。"
            )
            page.screenshot(path=str(evidence / "api-agent-answer.png"))
            page.goto(origin + "/settings")
            page.get_by_role("button", name="AI 服务").click()
            page.get_by_label("接入方式").select_option("codex")
            page.get_by_label("服务名称", exact=True).fill("Codex 验收")
            page.get_by_label("模型", exact=True).fill("synthetic-codex")
            page.get_by_role("button", name="保存服务配置", exact=True).click()
            page.get_by_role("button", name="使用官方账号授权", exact=True).click()
            expect(page.get_by_text("SYNTHETIC-ONLY", exact=True)).to_be_visible()
            expect(page.get_by_text("已授权 synthetic@example.invalid", exact=True)).to_be_visible(
                timeout=20000
            )
            page.get_by_role("button", name="查看可用模型", exact=True).click()
            expect(page.get_by_text("可用模型：synthetic-codex", exact=False)).to_be_visible()
            codex_row = page.locator(".file-row").filter(has_text="Codex 验收")
            codex_row.get_by_role("button", name="测试连接", exact=True).click()
            expect(codex_row.get_by_text("当前配置连接测试通过", exact=True)).to_be_visible(
                timeout=20000
            )
            codex = next(
                p
                for p in api.get("/api/v1/providers").json()["data"]["items"]
                if p["kind"] == "codex"
            )
            page.goto(origin + "/assistant")
            page.get_by_label("服务商与模型").select_option(codex["id"])
            page.get_by_placeholder("继续提问，或换一个值得细想的问题…").fill("如何恢复？")
            page.get_by_role("button", name="发送问题", exact=True).click()
            expect(
                page.get_by_text("知识库 Agent 已完成 2 次资料查阅。", exact=True)
            ).to_be_visible(timeout=20000)
            page.goto(origin + "/settings")
            page.get_by_role("button", name="AI 服务").click()
            page.get_by_role("button", name="退出本应用的 Codex 账号", exact=True).click()
            expect(page.get_by_text("未完成 Codex 授权", exact=True)).to_be_visible(timeout=10000)
            page.screenshot(path=str(evidence / "codex-settings.png"))
            assert not errors, errors
            browser.close()
    result = {
        "browser_api_database": "real local services",
        "api_agent_search_read_answer": "passed with synthetic HTTP model",
        "codex_login_model_selection_answer_logout": "passed with simulated account and model",
        "real_account_authorization": "not verified",
        "real_model_answer_quality": "not verified",
        "note_unchanged": True,
        "both_connection_tests_and_current_revision_status": "passed with simulated model",
        "browser_errors": errors,
        "model_round_trips": len(captured),
    }
    (evidence / "agent-browser.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(result, ensure_ascii=False))
finally:
    server.terminate()
    try:
        server.wait(timeout=20)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
    bridge.shutdown()
    bridge.server_close()
    http.shutdown()
    http.server_close()
    log.close()
