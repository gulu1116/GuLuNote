"""One LAN worker per native address, or one private worker behind Compose."""

from dataclasses import dataclass
import http.client
import json
import os
import subprocess
import time

from app.core.types import uid
from app.infrastructure.runtime_gate import atomic_json
from app.platform.lan import addresses, network_status, public_port
from app.platform.processes import runtime_command


@dataclass
class Listener:
    process: subprocess.Popen
    deadline: float
    ready: bool = False

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def ready(bind, port, host):
    probe = http.client.HTTPConnection("127.0.0.1" if bind == "0.0.0.0" else bind, port, timeout=0.3)
    try:
        probe.request("GET", "/api/v1/health/ready", headers={"Host": f"{host}:{public_port()}"})
        response = probe.getresponse()
        return response.status == 200 and json.loads(response.read(4096))["data"]["ready"] is True
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        probe.close()


class LANListeners:
    def __init__(self, root):
        self.status = root / "runtime/lan-status.json"
        self.port = int(os.getenv("GULUNOTE_LAN_PORT", str(public_port())))
        self.bind = os.getenv("GULUNOTE_LAN_BIND")
        self.listeners: dict[str, Listener] = {}
        self.failed: set[str] = set()
        self.hosts = []
        self.published = {}
        self.write("disabled")

    def write(self, state, **fields):
        if state == "running":
            fields["opening"] = self.published.get("opening") or uid()
        self.state = state
        status = {"state": state, **fields}
        if status != self.published:
            atomic_json(self.status, status)
            self.published = status

    def stop(self):
        # Revoke the shared session before waiting for any worker to exit.
        self.write("disabled")
        for listener in self.listeners.values():
            listener.close()
        self.listeners.clear()
        self.failed.clear()
        self.hosts = []

    def command(self, cmd):
        if cmd["action"] == "disable":
            self.stop()
            self.write("disabled", operation_id=cmd["operation_id"])
            return
        if self.state in {"running", "starting", "waiting", "authorizing"}:
            return
        hosts = addresses()
        if not hosts:
            self.write("failed", error="未检测到局域网地址，请连接 Wi-Fi 或有线网络后重试")
            return
        if os.name == "nt" and os.getenv("GULUNOTE_DESKTOP_ROOT"):
            self.write("authorizing", operation_id=cmd["operation_id"])
            try:
                from app.desktop.config import DesktopConfig
                from app.desktop.lan import firewall

                firewall(DesktopConfig(), True)
            except Exception:
                self.write("failed", error="未获得局域网系统授权。请重新开启并确认允许 GuLuNote 访问本地网络。")
                return
        self.write("starting", operation_id=cmd["operation_id"])
        self._sync(hosts, time.monotonic())

    def _sync(self, hosts, now):
        self.refresh_at = now + 2
        self.hosts = hosts
        binds = [self.bind] if self.bind else hosts
        self.failed.intersection_update(binds)
        for bind in self.listeners.keys() - set(binds):
            self.listeners.pop(bind).close()
        if not self.listeners:
            self.write("starting" if hosts else "waiting")
        for bind in binds:
            if bind in self.listeners or bind in self.failed:
                continue
            env = {**os.environ, "GULUNOTE_LAN_BIND": bind, "GULUNOTE_LAN_PORT": str(self.port)}
            try:
                worker = subprocess.Popen(
                    runtime_command("api-lan"), env=env,
                    creationflags=0x08000000 if os.name == "nt" else 0,
                )
            except OSError:
                self.failed.add(bind)
            else:
                self.listeners[bind] = Listener(worker, now + 20)

    def tick(self):
        if self.state not in {"starting", "running", "waiting"}:
            return
        now = time.monotonic()
        # Compose publishes an explicit list of host addresses outside this process.
        if not self.bind and now >= self.refresh_at:
            self._sync(addresses(), now)
        if not self.hosts:
            return
        network = network_status() if self.state == "starting" else None
        if network and network["state"] == "failed":
            self.stop()
            self.write("failed", error=network["message"])
            return

        active = []
        for bind, listener in list(self.listeners.items()):
            if listener.process.poll() is not None or (not listener.ready and now >= listener.deadline):
                self.listeners.pop(bind).close()
                self.failed.add(bind)
                continue
            if not listener.ready and (not network or network["state"] == "ready"):
                listener.ready = ready(bind, self.port, self.hosts[0] if self.bind else bind)
            if listener.ready:
                active.extend(self.hosts if self.bind else [bind])

        if active:
            self.write("running", hosts=sorted(active), unavailable=sorted(self.failed))
        elif self.listeners:
            self.write("starting")
        else:
            self.stop()
            self.write("failed", error=network["message"] if network and network["state"] != "ready"
                       else "局域网服务未就绪，请检查端口占用后重试")
