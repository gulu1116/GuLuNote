"""Private Unix-socket service, deployed without application data or host credentials."""

import atexit
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import subprocess
import threading
import time
from uuid import UUID

from .protocol import BridgeError, CodexProcess, VERSION
from .limits import MAX_BRIDGE_BYTES


class Manager:
    def __init__(self, root, factory=CodexProcess):
        self.root, self.factory = Path(root), factory
        self.lock = threading.RLock()
        self.clients = {}
        self.running = {}
        self.used = {}
        self.leases = {}

    def client(self, identity):
        with self.lock:
            client = self.clients.get(identity)
            if client and client.closed:
                client.close()
                del self.clients[identity]
                client = None
            if client is None:
                if len(self.clients) >= 8:
                    idle = next(
                        (
                            key
                            for key, value in self.clients.items()
                            if not self.leases.get(key)
                            and not value.turn_lock.locked()
                            and not (value.login and value.login["state"] == "pending")
                        ),
                        None,
                    )
                    if idle is None:
                        raise BridgeError("CODEX_BUSY")
                    self.clients.pop(idle).close()
                client = self.factory(self.root.joinpath(*identity))
                self.clients[identity] = client
            return client

    def call(self, data):
        if not isinstance(data, dict):
            raise BridgeError("INVALID_INPUT")
        if data.get("action") == "health":
            if set(data) != {"action"}:
                raise BridgeError("INVALID_INPUT")
            return {"ready": True, "version": VERSION}
        try:
            identity = tuple(
                str(UUID(data[k])) for k in ("library_id", "library_epoch", "provider_id")
            )
            action = data["action"]
        except (KeyError, ValueError, TypeError, AttributeError):
            raise BridgeError("INVALID_INPUT") from None
        if action == "cancel":
            with self.lock:
                event = self.running.get((identity, data.get("request_id")))
                if event:
                    event.set()
            return {"cancelled": True}
        with self.lock:
            client = self.client(identity)
            self.leases[identity] = self.leases.get(identity, 0) + 1
        try:
            return self.dispatch(client, identity, action, data)
        finally:
            with self.lock:
                self.leases[identity] -= 1
                if not self.leases[identity]:
                    del self.leases[identity]

    def dispatch(self, client, identity, action, data):
        if action == "status":
            return client.status()
        if action in {"login", "browser_login", "cancel_login", "logout"}:
            try:
                revision = int(data["revision"])
                if revision < 1:
                    raise ValueError()
                operation_id = str(UUID(data["operation_id"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise BridgeError("INVALID_INPUT") from None
            if action == "browser_login":
                with self.lock:
                    if any(
                        c is not client and c.login and c.login["state"] == "pending"
                        for c in self.clients.values()
                    ):
                        raise BridgeError("CODEX_LOGIN_PENDING")
                    result = client.control(action, revision, operation_id)
            else:
                result = client.control(action, revision, operation_id)
            if action == "logout":
                with self.lock:
                    for (key, _), event in self.running.items():
                        if key == identity:
                            event.set()
            return result
        if action == "models":
            result = client.rpc("model/list", {"limit": 100, "includeHidden": False})
            return {
                "items": [
                    {k: item.get(k) for k in ("id", "model", "displayName", "isDefault")}
                    for item in result.get("data", [])
                ]
            }
        if action != "invoke":
            raise BridgeError("INVALID_INPUT")
        try:
            request_id = str(UUID(data["request_id"]))
            model, messages = data["model"], data["messages"]
            if not isinstance(model, str) or not 0 < len(model) <= 255:
                raise ValueError()
            # Three prior exchanges + two instructions + question + seven tool exchanges.
            if not isinstance(messages, list) or not 0 < len(messages) <= 24:
                raise ValueError()
            if any(
                not isinstance(m, dict)
                or set(m) != {"role", "content"}
                or m["role"] not in {"system", "user", "assistant"}
                or not isinstance(m["content"], str)
                for m in messages
            ):
                raise ValueError()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise BridgeError("INVALID_INPUT") from None
        key = identity, request_id
        with self.lock:
            self.used = {k: t for k, t in self.used.items() if time.monotonic() - t < 86400}
            if key in self.used:
                raise BridgeError("CODEX_ALREADY_DISPATCHED")
            self.used[key] = time.monotonic()
            cancelled = threading.Event()
            self.running[key] = cancelled
        try:
            return client.answer(model, messages, cancelled)
        finally:
            with self.lock:
                self.running.pop(key, None)

    def close(self):
        for client in self.clients.values():
            client.close()


if os.name != "nt":
    class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Neither credentials, device codes nor note contents enter access logs.

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/call" or not 0 < length <= MAX_BRIDGE_BYTES:
                raise BridgeError("INVALID_INPUT")
            self.connection.settimeout(10)
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise BridgeError("INVALID_INPUT")
            result = {"data": self.server.manager.call(data)}
            status = 200
        except BridgeError as exc:
            status, result = 422, {"error": exc.code}
        except (ValueError, KeyError, TypeError, AttributeError):
            status, result = 422, {"error": "INVALID_INPUT"}
        except Exception:
            status, result = 503, {"error": "CODEX_UNAVAILABLE"}
        body = json.dumps(result, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (OSError, TimeoutError):
            pass


def main():
    binary = os.getenv("GULUNOTE_CODEX_BINARY", "/usr/local/bin/codex")
    version = subprocess.check_output([binary, "--version"], text=True).strip()
    if version != "codex-cli " + VERSION:
        raise RuntimeError("Unsupported Codex binary version")
    if os.name == "nt":
        from .transport import serve_pipe

        manager = Manager(os.environ["GULUNOTE_CODEX_AUTH"])
        atexit.register(manager.close)
        serve_pipe(os.environ["GULUNOTE_CODEX_PIPE"], manager)
        return
    os.umask(0o077)
    path = Path("/run/codex/bridge.sock")
    path.unlink(missing_ok=True)
    if os.getenv("GULUNOTE_CODEX_AUTH_RELAY") == "1":
        from .auth_relay import server as callback_server

        relay = callback_server()
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        atexit.register(relay.server_close)
    manager = Manager("/auth")
    atexit.register(manager.close)
    with UnixServer(str(path), Handler) as server:
        os.chmod(path, 0o600)
        server.manager = manager
        server.serve_forever()


if __name__ == "__main__":
    main()
