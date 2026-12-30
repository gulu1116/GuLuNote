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
        with locks.try_exclusive(path) as owned:
            assert not owned
    assert subprocess.run([sys.executable, "-c", script, str(path), str(locks.LOCK_EX)], env=env).returncode == 0


def test_nonblocking_lock_releases_after_body_error_and_propagates_io_errors(tmp_path):
    path = tmp_path / "exclusive.lock"
    with pytest.raises(BlockingIOError, match="body"), locks.try_exclusive(path) as owned:
        assert owned
        raise BlockingIOError("body")
    with locks.try_exclusive(path) as owned:
        assert owned
    with pytest.raises(FileNotFoundError), locks.try_exclusive(tmp_path / "absent" / "lock"):
        pytest.fail("missing directory should not look like contention")


def test_desktop_requests_and_stale_status_respect_launcher_owner(tmp_path):
    from types import SimpleNamespace

    from app.desktop import lifecycle

    cfg = SimpleNamespace(root=tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    status = {"state": "running"}
    (runtime / "desktop-status.json").write_text(json.dumps(status), encoding="utf-8")
    lock = runtime / "launcher.lock"
    with lifecycle.exclusive(lock):
        assert lifecycle.state(cfg) == status
        with pytest.raises(RuntimeError, match="请先退出 GuLuNote"), lifecycle.exclusive(lock):
            pytest.fail("second maintenance owner acquired launcher")
        (runtime / "offline.locked").touch()
        with pytest.raises(RuntimeError, match="正在离线维护"):
            lifecycle.request(cfg, "open")
    assert lifecycle.state(cfg) == {"state": "stopped", "unclean_shutdown": True}
    with pytest.raises(RuntimeError, match="尚未运行"):
        lifecycle.request(cfg, "open")
    assert not list(runtime.glob("request-*.json"))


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


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("failure", [None, "ownership", "resume", "timeout", "exit"])
def test_windows_children_are_owned_before_resume_and_cleaned_up(monkeypatch, limited, failure):
    import ctypes
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from app.platform import processes

    events = []
    setup = {}
    handle = object()

    def assign(job, pid):
        assert job is handle and pid == 7
        events.append("owned")
        if failure == "ownership":
            raise OSError("ownership")

    def communicate(*args, **kwargs):
        events.append("communicate")
        assert kwargs["timeout"] == 4
        if failure == "timeout":
            raise subprocess.TimeoutExpired("cmd", 4)
        return b"out", b"err"

    process = MagicMock(_handle=7, returncode=int(failure == "exit"))
    process.__enter__.return_value = process
    process.communicate.side_effect = communicate
    process.poll.return_value = None if failure in ("ownership", "resume") else process.returncode
    process.kill.side_effect = lambda: events.append("kill")
    process.wait.side_effect = lambda: events.append("wait")
    factory = MagicMock(return_value=process)
    job = SimpleNamespace(
        JOB_OBJECT_LIMIT_PROCESS_MEMORY=1, JOB_OBJECT_LIMIT_PROCESS_TIME=2,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=4, JobObjectExtendedLimitInformation=5,
        CreateJobObject=lambda a, b: handle,
        QueryInformationJobObject=lambda j, k: {"BasicLimitInformation": {}},
        SetInformationJobObject=lambda j, k, data: setup.update(data),
        AssignProcessToJobObject=assign,
        TerminateJobObject=lambda j, code: events.append("terminate"),
    )
    resume = MagicMock(side_effect=lambda pid: events.append("resume") or int(failure == "resume"))
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(processes, "subprocess", SimpleNamespace(
        Popen=factory, CompletedProcess=subprocess.CompletedProcess,
    ))
    monkeypatch.setattr(ctypes, "WinDLL", lambda dll: SimpleNamespace(NtResumeProcess=resume), raising=False)
    monkeypatch.setitem(sys.modules, "win32job", job)
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(CloseHandle=lambda j: events.append("close")))

    def run():
        if limited:
            return processes.limited_run(["cmd"], check=True, timeout=4)
        tree = ProcessTree()
        try:
            return tree.run(["cmd"], check=True, timeout=4)
        finally:
            tree.close()

    if failure:
        error = {"timeout": subprocess.TimeoutExpired, "exit": subprocess.CalledProcessError}.get(failure, OSError)
        with pytest.raises(error):
            run()
    else:
        result = run()
        assert (result.stdout, result.stderr) == (b"out", b"err")
    assert factory.call_args.kwargs["creationflags"] == 0x08000004
    limits = setup["BasicLimitInformation"]
    assert limits["LimitFlags"] == (7 if limited else 4)
    if limited:
        assert limits["PerProcessUserTimeLimit"] == 200_000_000
        assert setup["ProcessMemoryLimit"] == 512 * 1024**2
    expected = ["owned"]
    if failure != "ownership":
        expected.append("resume")
    if failure in ("ownership", "resume"):
        expected.extend(["kill", "wait"])
    else:
        expected.append("communicate")
        if failure == "timeout":
            expected.extend(["terminate" if limited else "kill", "wait"])
    assert events == [*expected, "close"]


@pytest.mark.parametrize("fail", [False, True])
def test_windows_owner_lookup_always_closes_the_token(monkeypatch, fail):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.platform.processes import current_user_sid

    token = object()
    handle = object()
    close = Mock()
    opened = Mock(return_value=token)
    get = Mock(return_value=("owner", "ignored"), side_effect=OSError if fail else None)
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(
        GetCurrentProcess=lambda: handle, CloseHandle=close,
    ))
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(TOKEN_QUERY=8))
    monkeypatch.setitem(sys.modules, "win32security", SimpleNamespace(
        OpenProcessToken=opened, GetTokenInformation=get, TokenUser=1,
    ))
    if fail:
        with pytest.raises(OSError):
            current_user_sid()
    else:
        assert current_user_sid() == "owner"
    opened.assert_called_once_with(handle, 8)
    get.assert_called_once_with(token, 1)
    close.assert_called_once_with(token)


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
