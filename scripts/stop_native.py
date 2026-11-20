"""Request shutdown through the data-root control file; never signal an unverified PID."""

from app.platform import locks
import time
from app.core.config import Config
from app.infrastructure.runtime_gate import atomic_json

root = Config.load().root / "runtime"
with open(root / "instance.lock", "a") as lock:
    try:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
    except BlockingIOError:
        atomic_json(root / "stop-request.json", {"action": "stop"})
        for _ in range(300):
            try:
                locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
                print("服务已停止；数据已保留")
                break
            except BlockingIOError:
                time.sleep(0.1)
        else:
            raise SystemExit("停止超时，请检查服务日志；未向其他进程发送信号")
    else:
        print("服务未运行；数据已保留")
