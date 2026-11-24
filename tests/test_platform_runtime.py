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


@pytest.mark.skipif(os.name != "nt", reason="Windows Setup presence object")
def test_setup_presence_survives_one_owner_exiting_and_disappears_after_last(monkeypatch):
    import pywintypes
    import win32api
    import win32con
    import win32event
    from uuid import uuid4
    from app.platform import presence
    from app.platform.presence import installed_runtime

    # An installed application may legitimately be running during unit tests.
    # Verify handle lifetime on a dedicated name, then test Setup separately.
    NAME = r"Global\GuLuNote-Test-" + uuid4().hex
    monkeypatch.setattr(presence, "NAME", NAME)

    def exists():
        try:
            handle = win32event.OpenMutex(win32con.SYNCHRONIZE, False, NAME)
        except pywintypes.error as exc:
            assert exc.winerror == 2
            return False
        win32api.CloseHandle(handle)
        return True

    assert not exists()
    with installed_runtime():
        with installed_runtime():
            assert exists()
        assert exists()
    assert not exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows ANSI vendor directory aliases")
def test_ascii_junction_preserves_original_data_and_refuses_wrong_target(tmp_path, monkeypatch):
    from uuid import uuid4
    import win32api
    import _winapi
    from app.platform.legacy_paths import directory

    source = tmp_path / "中文目录"
    source.mkdir()
    (source / "private.txt").write_text("original data", encoding="utf-8")
    monkeypatch.setattr(win32api, "GetShortPathName", lambda value: value)
    identity = str(uuid4())
    alias = directory(source, identity)
    parent = alias.parent
    try:
        assert str(alias).isascii() and alias.resolve() == source.resolve()
        assert (alias / "private.txt").read_text() == "original data"
        alias.rmdir()
        assert (source / "private.txt").exists()
        other = tmp_path / "other"
        other.mkdir()
        _winapi.CreateJunction(str(other), str(alias))
        with pytest.raises(RuntimeError):
            directory(source, identity)
        assert other.exists() and (source / "private.txt").exists()
    finally:
        if alias.is_junction():
            alias.rmdir()
        parent.rmdir()
