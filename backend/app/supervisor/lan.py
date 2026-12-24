"""Own separate LAN listeners; disabling closes every public business process."""

from app.core.types import uid
import http.client
import os
import subprocess
import time
from app.infrastructure.runtime_gate import atomic_json
from app.platform.lan import addresses, public_port, network_status
from app.platform.processes import runtime_command


class LANListeners:
    def __init__(self, root):
        self.status = root / "runtime/lan-status.json"
        self.processes = []
        self.started = 0
        self.binds = []
        self.port = int(os.getenv("GULUNOTE_LAN_PORT", str(public_port())))
        self.state = "disabled"
        self.write("disabled")

    def write(self, state, **fields):
        if state == "running":
            fields["opening"] = uid()
        self.state = state
        atomic_json(self.status, {"state": state, **fields})

    def stop(self):
        self.write("disabled")
        for p in self.processes:
            p.terminate()
        for p in self.processes:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        self.processes.clear()

    def command(self, cmd):
        if cmd["action"] == "enable" and self.state in {"running", "starting", "authorizing"} and self.processes and all(p.poll() is None for p in self.processes):
            return
        self.stop()
        if cmd["action"] == "disable":
            self.write("disabled", operation_id=cmd["operation_id"])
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
                self.write("failed", error="未获得局域网系统授权。请重新开启，并在部署电脑确认允许 GuLuNote 访问本地网络；本机使用不受影响。")
                return
        self.binds = [os.environ["GULUNOTE_LAN_BIND"]] if os.getenv("GULUNOTE_LAN_BIND") else hosts
        try:
            for bind in self.binds:
                env = {**os.environ, "GULUNOTE_LAN_BIND": bind, "GULUNOTE_LAN_PORT": str(self.port)}
                self.processes.append(
                    subprocess.Popen(
                        runtime_command("api-lan"),
                        env=env,
                        creationflags=0x08000000 if os.name == "nt" else 0,
                    )
                )
            self.started = time.monotonic()
            self.write("starting", operation_id=cmd["operation_id"])
        except OSError:
            self.stop()
            self.write("failed", error="局域网服务启动失败，请检查端口是否被其他应用占用")

    def tick(self):
        if self.processes and any(p.poll() is not None for p in self.processes):
            self.stop()
            self.write("failed", error="局域网服务已停止，请检查端口占用后重新开启")
        if self.state != "starting":
            return
        ready = True
        for bind in self.binds:
            probe = http.client.HTTPConnection(
                "127.0.0.1" if bind == "0.0.0.0" else bind, self.port, timeout=0.3
            )
            try:
                probe.request(
                    "GET",
                    "/api/v1/health/ready",
                    headers={"Host": f"{addresses()[0]}:{public_port()}"},
                )
                ready = ready and probe.getresponse().status == 200
            except (OSError, http.client.HTTPException, IndexError):
                ready = False
            finally:
                probe.close()
        network = network_status()
        if network and network["state"] == "failed":
            self.stop()
            self.write("failed", error=network["message"])
        elif ready and (not network or network["state"] == "ready"):
            self.write("running")
        elif time.monotonic() - self.started > 20:
            self.stop()
            self.write("failed", error=network["message"] if network and network["state"] != "ready"
                       else "局域网服务未就绪，请检查端口占用后重试")
