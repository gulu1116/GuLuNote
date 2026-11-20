"""Exercise real cross-process locking and packaged role boundaries."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.platform import locks
from app.platform.files import durable_write
from app.platform.processes import ProcessTree, runtime_command


def test_shared_locks_exclude_writer_and_release_after_exit(tmp_path):
    path = tmp_path / "shared.lock"
    script = """
import sys
from app.platform import locks
with open(sys.argv[1], 'a') as lock:
    try:
        locks.flock(lock, int(sys.argv[2]) | locks.LOCK_NB)
    except BlockingIOError:
        sys.exit(7)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    with path.open("a") as owner:
        locks.flock(owner, locks.LOCK_SH)
        shared = subprocess.run([sys.executable, "-c", script, str(path), str(locks.LOCK_SH)], env=env)
        writer = subprocess.run([sys.executable, "-c", script, str(path), str(locks.LOCK_EX)], env=env)
        assert shared.returncode == 0 and writer.returncode == 7
    assert subprocess.run([sys.executable, "-c", script, str(path), str(locks.LOCK_EX)], env=env).returncode == 0


def test_durable_write_does_not_publish_partial_file(tmp_path):
    path = tmp_path / "中文" / "journal.json"
    durable_write(path, json.dumps({"phase": "old"}).encode())
    durable_write(path, json.dumps({"phase": "completed"}).encode())
    assert json.loads(path.read_bytes()) == {"phase": "completed"}
    assert not list(path.parent.glob("*.tmp"))


def test_frozen_commands_use_console_entry_and_allowlisted_role(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(Path("app") / "GuLuNote.exe"))
    command = runtime_command("pdf-extract", "资料.pdf")
    assert Path(command[0]).name == "GuLuNote.Cli.exe"
    assert command[1:] == ["_run", "pdf-extract", "资料.pdf"]
    with pytest.raises(ValueError):
        runtime_command("arbitrary.module")


def test_owned_process_receives_stdin_without_command_line_secrets():
    tree = ProcessTree()
    try:
        value = "private stdin 中文".encode("utf-8")
        result = tree.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                          input=value, capture_output=True, check=True, timeout=10)
        assert result.stdout == value
    finally:
        tree.close()
