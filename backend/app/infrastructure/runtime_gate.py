from contextlib import contextmanager
from pathlib import Path
import fcntl
import json
import os
import time
from app.core.errors import Problem
from uuid import uuid4


def durable_write(path: Path, content: bytes):
    created = []
    parent = path.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with open(temp, "xb") as f:
            os.chmod(temp, 0o600)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        for directory in dict.fromkeys([path.parent, *[p.parent for p in created]]):
            fd = os.open(directory, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    durable_write(path, json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def session_secret(root: Path):
    import secrets

    path = root / "secrets/session.key"
    # Readers must not observe an empty key while another API process starts.
    with open(root / "runtime/session-key.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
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
        self.generation = self.read_active().get("generation")

    def read_active(self):
        return json.loads(self.active.read_text()) if self.active.exists() else {}

    def check(self):
        if self.intent.exists():
            raise Problem("MAINTENANCE", "系统维护中，修改会保留在浏览器，请稍后重试", 423, True)
        if self.read_active().get("generation") != self.generation:
            raise Problem("LIBRARY_EPOCH_CHANGED", "知识库已切换，请重新连接并检查本机草稿")

    @contextmanager
    def shared(self):
        self.check()
        with open(self.root / "runtime/write.lock", "a") as f:
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Problem("MAINTENANCE", "维护操作正在等待完成，请稍后重试", 423, True)
                    time.sleep(0.02)
            try:
                self.check()
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
