"""Own separate LAN listeners; disabling closes every public business process."""

import http.client
import os
import subprocess
import time
from app.infrastructure.runtime_gate import atomic_json
from app.platform.lan import addresses, public_port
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
        self.state = state
        atomic_json(self.status, {"state": state, **fields})

    def stop(self):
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
        self.stop()
        if cmd["action"] == "disable":
            self.write("disabled", operation_id=cmd["operation_id"])
            return
        hosts = addresses()
        if not hosts:
            self.write("failed", error="未检测到局域网地址，请连接 Wi-Fi 或有线网络后重试")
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
        if ready:
            self.write("running")
        elif time.monotonic() - self.started > 20:
            self.stop()
            self.write("failed", error="局域网服务未就绪，请检查端口占用后重试")
