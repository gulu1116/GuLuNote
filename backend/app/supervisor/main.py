"""Local process owner. Stop never deletes user data."""

from contextlib import ExitStack
from app.platform import locks
import os
import signal
import subprocess
import time
import json
from app.infrastructure.runtime_gate import atomic_json
from app.core.config import Config
from app.platform.processes import reap, runtime_command, wait_for_exit


def _terminate(process):
    if os.name != "nt" or not wait_for_exit(process, 10):
        process.terminate()


def _stop_children(cfg, children):
    # Register in reverse: ask for a graceful stop, terminate, then reap all.
    # A failed IPC write or a broken child must not skip the remaining processes.
    with ExitStack() as stop:
        for child in reversed(children):
            stop.callback(reap, child, 10)
        for child in reversed(children):
            stop.callback(_terminate, child)
        if os.name == "nt" and children:
            try:
                if len(children) > 1:
                    stop.callback(wait_for_exit, children[1], 25)
                    atomic_json(cfg.root / "runtime/worker-stop.json", {"action": "stop"})
            finally:
                atomic_json(cfg.root / "runtime/api-stop.json", {"action": "stop"})


def main():
    cfg = Config.load()
    cfg.prepare()
    with ExitStack() as cleanup:
        lock = cleanup.enter_context(open(cfg.root / "runtime/instance.lock", "a"))
        try:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("此数据目录已有运行实例")
        from app.supervisor.backup import recover_maintenance

        recover_maintenance(cfg)
        from app.infrastructure.db import Database
        from app.modules.transfer.importer import recover_imports

        recovery_db = Database(cfg)
        try:
            recovery_db.gate.check()
            recovery_db.verify()
            recover_imports(recovery_db)
        finally:
            recovery_db.engine.dispose()
        pid = cfg.root / "runtime/supervisor.pid"
        cleanup.callback(pid.unlink, missing_ok=True)
        pid.write_text(str(os.getpid()))
        children = []
        from app.supervisor.lan import LANListeners

        lan = LANListeners(cfg.root)
        cleanup.callback(_stop_children, cfg, children)
        cleanup.callback(lan.stop)
        (cfg.root / "runtime/lan-command.json").unlink(missing_ok=True)
        shutdown = cfg.root / "runtime/stop-request.json"
        shutdown.unlink(missing_ok=True)

        def stop(*args):
            raise SystemExit(0)

        for signum in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(signum, stop)
            cleanup.callback(signal.signal, signum, previous)
        (cfg.root / "runtime/api-stop.json").unlink(missing_ok=True)
        children.append(
            subprocess.Popen(
                runtime_command("api-admin"),
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        )
        (cfg.root / "runtime/worker-stop.json").unlink(missing_ok=True)
        children.append(
            subprocess.Popen(
                runtime_command("worker"), creationflags=0x08000000 if os.name == "nt" else 0
            )
        )
        print("GuLuNote API: http://127.0.0.1:" + os.getenv("GULUNOTE_PORT", "8000"), flush=True)
        command = cfg.root / "runtime/lan-command.json"
        while all(p.poll() is None for p in children[:2]):
            if shutdown.exists():
                shutdown.unlink()
                stop()
            if command.exists():
                try:
                    cmd = json.loads(command.read_text(encoding="utf-8"))
                    command.unlink()
                    lan.command(cmd)
                except (OSError, ValueError, KeyError):
                    lan.stop()
                    lan.write("failed", error="局域网开关请求未完成，请重试")
            lan.tick()
            time.sleep(0.5)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
