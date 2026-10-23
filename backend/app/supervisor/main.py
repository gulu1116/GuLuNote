"""Local process owner. Stop never deletes user data."""

import fcntl
import os
import signal
import subprocess
import sys
import time
import json
from app.infrastructure.runtime_gate import atomic_json
from app.core.config import Config


def main():
    cfg = Config.load()
    cfg.prepare()
    lock = open(cfg.root / "runtime/instance.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("此数据目录已有运行实例")
    (cfg.root / "runtime/supervisor.pid").write_text(str(os.getpid()))
    children = []
    shutdown = cfg.root / "runtime/stop-request.json"
    shutdown.unlink(missing_ok=True)

    def stop(*args):
        for p in children:
            p.terminate()
        for p in children:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        (cfg.root / "runtime/supervisor.pid").unlink(missing_ok=True)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children.append(
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:admin",
                "--factory",
                "--host",
                os.getenv("GULUNOTE_BIND", "127.0.0.1"),
                "--port",
                os.getenv("GULUNOTE_PORT", "8000"),
            ]
        )
    )
    children.append(subprocess.Popen([sys.executable, "-m", "app.worker.main"]))
    print("GuLuNote API: http://127.0.0.1:" + os.getenv("GULUNOTE_PORT", "8000"), flush=True)
    lan = None
    command = cfg.root / "runtime/lan-command.json"
    status = cfg.root / "runtime/lan-status.json"
    atomic_json(status, {"state": "disabled"})
    while all(p.poll() is None for p in children[:2]):
        if shutdown.exists():
            shutdown.unlink()
            stop()
        if command.exists():
            cmd = json.loads(command.read_text())
            command.unlink()
            if cmd["action"] == "disable":
                if lan:
                    lan.kill()
                    lan.wait()
                    children.remove(lan)
                    lan = None
                atomic_json(status, {"state": "disabled", "operation_id": cmd["operation_id"]})
            elif not lan:
                cert = os.getenv("GULUNOTE_TLS_CERT")
                key = os.getenv("GULUNOTE_TLS_KEY")
                if not cert or not key:
                    atomic_json(
                        status, {"state": "failed", "error": "请先配置受手机信任的证书与私钥"}
                    )
                else:
                    port = os.getenv("GULUNOTE_LAN_PORT", "8443")
                    lan = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "uvicorn",
                            "app.main:api",
                            "--factory",
                            "--host",
                            "0.0.0.0",
                            "--port",
                            port,
                            "--ssl-certfile",
                            cert,
                            "--ssl-keyfile",
                            key,
                        ]
                    )
                    children.append(lan)
                    time.sleep(0.3)
                    atomic_json(
                        status,
                        {"state": "running" if lan.poll() is None else "failed", "port": port},
                    )
        time.sleep(0.5)
    stop()


if __name__ == "__main__":
    main()
