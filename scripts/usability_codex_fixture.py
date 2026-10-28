"""Simulated account consent for real browser/API acceptance, not a real login."""

import json
import threading
from app.codex_bridge.protocol import CodexProcess
from app.codex_bridge.server import Handler, UnixServer, Manager


class Account(CodexProcess):
    auto_auth = False

    def __init__(self, directory):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.login_lock = self.lock = threading.RLock()
        self.turn_lock = threading.Lock()
        self.closed = False
        self.authenticated = False
        self.login = None
        self.polls = 0

    def start_browser_login(self, operation):
        self.polls = 0
        self.login = {
            "type": "chatgpt",
            "state": "pending",
            "loginId": "synthetic-only",
            "authUrl": "https://auth.openai.com/synthetic-gulunote-login",
            "operation_id": operation,
        }
        return dict(self.login)

    def status(self):
        if self.login and self.login["state"] == "pending":
            self.polls += 1
            if self.auto_auth and self.polls >= 2:
                self.authenticated = True
                self.login["state"] = "completed"
        return {
            "authenticated": self.authenticated,
            "account": {"email": "synthetic@example.invalid"} if self.authenticated else None,
            "login": self.login,
        }

    def cancel_login(self):
        if self.login:
            self.login["state"] = "cancelled"
        return {"cancelled": True}

    def logout(self):
        self.authenticated = False
        self.login = None
        return {"authenticated": False}

    def rpc(self, method, params):
        assert method == "model/list"
        return {"data": [{"id": "synthetic-codex", "model": "synthetic-codex", "isDefault": True}]}

    def answer(self, model, messages, cancelled):
        assert self.authenticated
        if "连接测试" in messages[0]["content"]:
            return {"answer": "ok", "citations": []}
        tools = [m for m in messages if m["role"] == "user" and m["content"].startswith("工具结果")]
        if not tools:
            return {"action": "search_notes", "query": "验收"}
        if len(tools) == 1:
            found = json.loads(tools[0]["content"].split("：", 1)[1])["items"][0]
            return {"action": "read_note", "note_id": found["note_id"]}
        return {
            "action": "final",
            "result": {
                "answer": "校验值 GULU-42"
                if "完成知识库工具测试" in messages[0]["content"]
                else "Codex 合成回答",
                "citations": ["E1"],
            },
        }

    def close(self):
        self.closed = True


def start(root):
    path = root / "runtime/usability-codex.sock"
    path.unlink(missing_ok=True)
    server = UnixServer(str(path), Handler)
    server.manager = Manager(root / "synthetic-auth", factory=Account)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, path
