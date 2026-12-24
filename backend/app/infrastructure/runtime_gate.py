from contextlib import contextmanager
from pathlib import Path
from app.platform import locks
import json
import time
from app.core.errors import Problem
from app.platform.files import durable_write


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    durable_write(path, json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def session_secret(root: Path):
    import secrets

    path = root / "secrets/session.key"
    # Readers must not observe an empty key while another API process starts.
    with open(root / "runtime/session-key.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX)
        if not path.exists():
            durable_write(path, secrets.token_bytes(32))
        secret = path.read_bytes()
        if len(secret) != 32:
            raise ValueError("会话密钥文件损坏，请检查 secrets/session.key；未覆盖现有文件")
        return secret


class RuntimeGate:
    def __init__(self, root):
        self.root = root
        self.intent = root / "runtime/maintenance.json"
        self.active = root / "runtime/active.json"
        self.original = self.read_active()
        self.generation = self.original.get("generation")
        self.journal = root / "runtime/restore-journal.json"

    def read_active(self):
        return json.loads(self.active.read_text(encoding="utf-8")) if self.active.exists() else {}

    def check(self):
        if self.intent.exists():
            raise Problem("MAINTENANCE", "系统维护中，修改会保留在浏览器，请稍后重试", 423, True)
        if self.read_active() != self.original:
            raise Problem("LIBRARY_EPOCH_CHANGED", "知识库已切换，请重新连接并检查本机草稿")

        journal = (
            json.loads(self.journal.read_text(encoding="utf-8")) if self.journal.exists() else {}
        )
        if self.original.get("cutover") or (
            journal.get("id") and journal.get("phase") != "aborted"
        ):
            if journal.get("phase") != "released" or journal.get("new") != self.original:
                raise Problem("MAINTENANCE", "Verify the active suite before writes", 423)

    @contextmanager
    def shared(self):
        self.check()
        with open(self.root / "runtime/write.lock", "a") as f:
            deadline = time.monotonic() + 2
            while True:
                try:
                    locks.flock(f, locks.LOCK_SH | locks.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Problem("MAINTENANCE", "维护操作正在等待完成，请稍后重试", 423, True)
                    time.sleep(0.02)
            try:
                self.check()
                yield
            finally:
                locks.flock(f, locks.LOCK_UN)
