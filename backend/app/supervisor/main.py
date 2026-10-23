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
    from app.supervisor.backup import recover_maintenance

    recover_maintenance(cfg)
    from app.infrastructure.db import Database
    from app.modules.transfer.importer import recover_imports

    recovery_db = Database(cfg)
    try:
        recover_imports(recovery_db)
    finally:
        recovery_db.engine.dispose()
    (cfg.root / "runtime/supervisor.pid").write_text(str(os.getpid()))
    children = []
    shutdown = cfg.root / "runtime/stop-request.json"
    shutdown.unlink(missing_ok=True)

    def stop(*args, code=0):
        for p in children:
            p.terminate()
        for p in children:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        (cfg.root / "runtime/supervisor.pid").unlink(missing_ok=True)
        raise SystemExit(code)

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
                "--no-access-log",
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
    lan_started = 0
    while all(p.poll() is None for p in children[:2]):
        if lan and lan.poll() is not None:
            children.remove(lan)
            lan = None
            atomic_json(status, {"state": "failed", "error": "局域网监听进程已退出，可重新启用"})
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
                            "--no-access-log",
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
                    lan_started = time.monotonic()
                    atomic_json(
                        status,
                        {"state": "starting", "port": port},
                    )
        if lan and json.loads(status.read_text()).get("state") == "starting":
            import http.client
            import ssl

            probe = http.client.HTTPSConnection(
                "127.0.0.1", int(port), timeout=0.5, context=ssl._create_unverified_context()
            )
            try:
                probe.request("GET", "/api/v1/health/ready")
                if probe.getresponse().status == 200:
                    atomic_json(
                        status,
                        {
                            "state": "running",
                            "port": port,
                            "urls": [o for o in cfg.origins if o.startswith("https://")],
                        },
                    )
            except OSError:
                if time.monotonic() - lan_started > 15:
                    lan.kill()
            finally:
                probe.close()
        time.sleep(0.5)
    stop(code=1)


if __name__ == "__main__":
    main()
