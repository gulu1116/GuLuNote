"""Single per-user owner of MySQL, services and offline maintenance."""

import json
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4
import urllib.request
import webbrowser

from app.desktop.database import PrivateMySQL
from app.infrastructure.runtime_gate import atomic_json
from app.platform import locks
from app.platform.processes import ProcessTree, runtime_command
from app.platform.presence import installed_runtime


def state(config):
    path = config.root / "runtime/desktop-status.json"
    if not path.exists():
        return {"state": "stopped"}
    value = json.loads(path.read_text(encoding="utf-8"))
    with (path.parent / "launcher.lock").open("a") as lock:
        try:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            return value
    if value.get("state") in {"running", "starting", "maintenance"}:
        return {**value, "state": "stopped", "unclean_shutdown": True}
    return value


def request(config, action, **values):
    identity = uuid4().hex
    root = config.root / "runtime"
    with (root / "launcher.lock").open("a") as lock:
        try:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise RuntimeError("GuLuNote 尚未运行，请先启动应用")
    atomic_json(root / f"request-{identity}.json", {"action": action, **values})
    result = root / f"result-{identity}.json"
    deadline = time.monotonic() + (600 if action in {"backup", "restore"} else 90)
    while time.monotonic() < deadline:
        if result.exists():
            value = json.loads(result.read_text(encoding="utf-8"))
            result.unlink()
            if "error" in value:
                raise RuntimeError(value["error"])
            return value
        time.sleep(0.2)
    raise TimeoutError("本机操作超时，请查看维护状态；原文件已保留")


class Lifecycle:
    def __init__(self, config, notify=lambda action: None):
        self.config = config
        self.notify = notify
        self.processes = ProcessTree()
        self.mysql = PrivateMySQL(config, self.processes)
        self.supervisor = None
        self.bridge = None
        self.running = False
        self.env = None
        self.logs = []

    def status(self, value, **extra):
        atomic_json(self.config.root / "runtime/desktop-status.json", {
            "state": value, "installation_id": self.config.values["installation_id"],
            "local_url": self.config.url, "pid": os.getpid(), **extra,
        })

    def spawn(self, role):
        log = (self.config.root / "logs" / f"{role}.log").open("ab")
        self.logs.append(log)
        environment = self.env
        if role == "codex-bridge":
            allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "PATH", "TEMP", "TMP", "LOCALAPPDATA", "PYTHONPATH", "PYTHONUTF8", "PYTHONIOENCODING"}
            environment = {key: value for key, value in self.env.items() if key.upper() in allowed or key.upper().startswith("GULUNOTE_CODEX_")}
        return self.processes.popen(runtime_command(role), env=environment, stdout=log, stderr=log,
                                creationflags=0x08000000 if os.name == "nt" else 0)

    def child_command(self, role, *args, timeout=180):
        result = self.processes.run(runtime_command(role, *args), env=self.env, capture_output=True,
                                timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0)
        if result.returncode:
            # Child logs can include connection URLs; keep diagnostics private.
            log = self.config.root / "logs" / f"{role}-failure.log"
            log.write_bytes(result.stderr[-64000:])
            raise RuntimeError(f"{role} 未完成，请查看本机诊断；原数据已保留")
        return result.stdout.decode("utf-8", errors="replace")

    def open_browser(self):
        if webbrowser.open(self.config.url):
            return
        browsers = sorted((self.config.bundle / "playwright").glob("chromium-*/chrome-win/chrome.exe"))
        if not browsers:
            raise RuntimeError("未找到浏览器，请修复安装")
        subprocess.Popen([str(browsers[0]), f"--user-data-dir={self.config.root / 'browser-profile'}", self.config.url])

    def check_bridge(self):
        if os.name != "nt":
            return
        from app.codex_bridge.transport import pipe_call
        from app.codex_bridge.protocol import VERSION
        from app.desktop.isolation_host import host_ready

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.bridge.poll() is not None:
                break
            try:
                value = pipe_call(self.config.pipe, {"action": "health"}, 2)["data"]
                if (value.get("ready") and value.get("version") == VERSION
                        and host_ready(self.env["GULUNOTE_CODEX_BINARY"])):
                    return
            except (OSError, ValueError, KeyError, TimeoutError):
                pass
            time.sleep(0.2)
        raise RuntimeError("AI 授权服务未就绪，请使用本版安装包修复安装")

    def start_services(self):
        self.supervisor = self.spawn("supervisor")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.supervisor.poll() is not None:
                raise RuntimeError("笔记服务启动失败，请查看本机诊断")
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(self.config.url + "/api/v1/health/ready", timeout=1) as response:
                    ready = json.load(response)["data"]["ready"]
                heartbeat = json.loads((self.config.library / "runtime/worker-status.json").read_text(encoding="utf-8"))
                if ready and time.time() - heartbeat["heartbeat"] < 10 and {"thumbnail", "export", "pdf_extract"} <= set(heartbeat["handlers"]):
                    break
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.3)
        else:
            raise RuntimeError("API 或后台任务未就绪，请查看本机诊断")

    def stop_services(self):
        if self.supervisor and self.supervisor.poll() is None:
            atomic_json(self.config.library / "runtime/stop-request.json", {"action": "stop"})
            try:
                self.supervisor.wait(timeout=65)
            except subprocess.TimeoutExpired:
                raise RuntimeError("应用尚未安全停止，未执行维护，请稍后重试")
        self.supervisor = None

    def maintenance(self, action, path, replace=False):
        source = Path(path).resolve()
        if action == "restore":
            from app.modules.transfer.archive import unpack, verify

            manifest = verify(unpack(source), "gulunote-backup")
            if not replace:
                return {"preview": manifest}
        self.status("maintenance", phase=action)
        self.stop_services()
        try:
            if action == "restore":
                protection = self.config.library / "backups" / f"before-restore-{uuid4().hex}.zip"
                self.child_command("backup", "backup", protection, timeout=600)
                self.child_command("backup", "restore", source, "--replace-existing", timeout=600)
            else:
                self.child_command("backup", "backup", source, timeout=600)
            return {"path": str(source), "state": "completed"}
        finally:
            self.start_services()
            self.status("running")

    def dispatch(self, cmd):
        action = cmd["action"]
        if action == "stop":
            self.running = False
            return {"state": "stopping"}
        if action == "open":
            self.open_browser()
        elif action in {"backup", "restore"}:
            return self.maintenance(action, cmd["path"], cmd.get("replace", False))
        elif action in {"open_backup", "open_restore", "open_connection", "open_diagnostics"}:
            self.notify(action)
        elif action == "reload_connection":
            self.stop_services()
            self.config.values = json.loads(self.config.path.read_text(encoding="utf-8"))
            self.env = self.config.environment()
            self.start_services()
        else:
            raise ValueError("不支持的本机操作")
        return {"state": "requested"}

    def run(self, *, browser=True):
        with (self.config.root / "runtime/launcher.lock").open("a") as owner, ExitStack() as lifetime:
            try:
                locks.flock(owner, locks.LOCK_EX | locks.LOCK_NB)
            except BlockingIOError:
                request(self.config, "open")
                self.notify("duplicate")
                return
            lifetime.enter_context(installed_runtime())
            try:
                from app.desktop.resources import verify

                self.status("starting", phase="checking installation")
                verify(self.config)
                self.status("starting", phase="database")
                self.mysql.start()
                from app.desktop.upgrade import recover

                recover(self.config)
                self.env = self.config.environment()
                self.check_upgrade()
                self.child_command("migrate")
                self.status("starting", phase="services")
                self.bridge = self.spawn("codex-bridge")
                self.check_bridge()
                self.start_services()
                from app.desktop.upgrade import confirm

                confirm(self.config)
                self.running = True
                self.status("running")
                if browser:
                    self.open_browser()
                while self.running:
                    if self.supervisor.poll() is not None:
                        raise RuntimeError("笔记服务意外退出；请重新启动并导出诊断")
                    for path in sorted((self.config.root / "runtime").glob("request-*.json")):
                        identity = path.stem.removeprefix("request-")
                        command = {}
                        try:
                            command = json.loads(path.read_text(encoding="utf-8"))
                            if not isinstance(command, dict):
                                command = {}
                                raise ValueError("无效的本机操作格式")
                            value = self.dispatch(command)
                        except Exception as exc:
                            value = {"error": str(exc)}
                        if command.get("reply", True):
                            atomic_json(path.with_name(f"result-{identity}.json"), value)
                        path.unlink(missing_ok=True)
                    time.sleep(0.2)
            except BaseException as exc:
                self.status("failed", error={"message": str(exc), "retryable": True})
                raise
            finally:
                self.running = False
                try:
                    try:
                        self.stop_services()
                    finally:
                        try:
                            if self.bridge and self.bridge.poll() is None:
                                self.bridge.terminate()
                                self.bridge.wait(timeout=15)
                        finally:
                            self.mysql.stop()
                finally:
                    self.processes.close()
                    from app.desktop.upgrade import recover

                    recover(self.config)
                    for log in self.logs:
                        log.close()
                    if state(self.config).get("state") != "failed":
                        self.status("stopped")

    def check_upgrade(self):
        """Never migrate a pre-existing schema in place across package revisions."""
        manifest = json.loads((self.config.bundle / "payload-manifest.json").read_text(encoding="utf-8"))
        old = self.config.values.get("active_version")
        target = manifest["version"]
        if old and old != target:
            from app.desktop.upgrade import upgrade

            previous = self.config.bundle.parent.parent / old / "GuLuNote.Cli.exe"
            if not previous.is_file():
                raise RuntimeError("旧版本程序缺失，无法创建升级保护备份，请先修复安装")
            protection = self.config.library / "backups" / f"before-upgrade-{uuid4().hex}.zip"
            self.processes.run([str(previous), "_run", "backup", "backup", str(protection)],
                               env=self.env, check=True, timeout=600,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            self.config.values["previous_version"] = old
            upgrade(self.config, self.mysql, manifest, self.env)
        self.config.values["active_version"] = target
        self.config.save()
