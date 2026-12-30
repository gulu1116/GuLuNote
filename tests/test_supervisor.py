"""The local supervisor must release its own children and instance lock on every exit."""

import json
import os
import signal
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.platform import locks
from app.supervisor import lan, main as supervisor


@pytest.mark.parametrize("exit_at", [
    "api", "worker", "tick", "request", "child", "signal", "stop-file", "terminate", "timeout",
])
def test_supervisor_reaps_started_roles_on_exit(db, tmp_path, monkeypatch, exit_at):
    cfg = replace(db.config, root=tmp_path / "test")
    runtime = cfg.root / "runtime"
    pid = runtime / "supervisor.pid"
    cfg.prepare()
    for name in ("api", "worker"):
        (runtime / f"{name}-stop.json").write_text("stale")
    monkeypatch.setattr(supervisor.Config, "load", lambda: cfg)
    handlers = {}
    monkeypatch.setattr(supervisor, "signal", SimpleNamespace(
        SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=handlers.__setitem__,
    ))
    monkeypatch.setattr(supervisor, "runtime_command", lambda role: [role])
    if exit_at in {"stop-file", "terminate", "timeout"}:
        monkeypatch.setattr(supervisor, "os", SimpleNamespace(
            name="posix" if exit_at == "terminate" else "nt", getpid=os.getpid, getenv=os.getenv,
        ))
    if exit_at == "stop-file":
        monkeypatch.setattr(supervisor, "atomic_json", Mock(side_effect=OSError("test failure")))
    children = {}

    def launch(command, **kwargs):
        role = command[0]
        name = "api" if role == "api-admin" else role
        assert not (runtime / f"{name}-stop.json").exists()
        assert pid.exists()
        if exit_at == name:
            raise OSError("cannot start " + role)
        child = Mock()
        child.poll.return_value = 1 if exit_at == "child" and name == "worker" else None
        if exit_at == "terminate" and name == "api":
            child.terminate.side_effect = OSError("test failure")
        if exit_at == "timeout":
            def wait(timeout=None):
                if timeout is not None:
                    raise subprocess.TimeoutExpired(name, timeout)
            child.wait.side_effect = wait
        children[role] = child
        return child

    ticks = 0

    def tick(listener):
        nonlocal ticks
        ticks += 1
        assert ticks == 1
        if exit_at == "tick":
            raise OSError("tick failed")
        if exit_at in {"request", "stop-file", "terminate", "timeout"}:
            (runtime / "stop-request.json").write_text('{"action": "stop"}')
        elif exit_at == "signal":
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        else:
            pytest.fail("unexpected supervisor loop")

    monkeypatch.setattr(supervisor, "subprocess", SimpleNamespace(Popen=launch, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(supervisor, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(lan.LANListeners, "tick", tick)
    if exit_at in {"stop-file", "terminate", "api", "worker", "tick"}:
        with pytest.raises(OSError, match="cannot start|tick failed|test failure"):
            supervisor.main()
    else:
        with pytest.raises(SystemExit) as stopped:
            supervisor.main()
        assert stopped.value.code == (1 if exit_at == "child" else 0)
    expected = {"api": [], "worker": ["api-admin"]}.get(exit_at, ["api-admin", "worker"])
    assert list(children) == expected
    for child in children.values():
        assert child.wait.called
    if exit_at == "terminate":
        children["worker"].terminate.assert_called_once()
    if exit_at == "timeout":
        for role, child in children.items():
            expected = [call(timeout=25)] if role == "worker" else []
            assert child.wait.call_args_list == expected + [call(timeout=10),call(timeout=10),call()]
            child.terminate.assert_called_once()
            child.kill.assert_called_once()
    assert not pid.exists()
    assert json.loads((runtime / "lan-status.json").read_text())["state"] == "disabled"
    with (runtime / "instance.lock").open("a") as lock:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)


@pytest.mark.parametrize("failure", ["status", "listener"])
def test_listener_shutdown_attempts_every_close_on_error(tmp_path, monkeypatch, failure):
    manager = lan.LANListeners(tmp_path)
    first, second = Mock(), Mock()
    manager.listeners.update({"one": first, "two": second})
    if failure == "status":
        monkeypatch.setattr(manager, "write", Mock(side_effect=OSError("cannot disable")))
    else:
        first.close.side_effect = OSError("cannot disable")
    with pytest.raises(OSError, match="cannot disable"):
        manager.stop()
    first.close.assert_called_once()
    second.close.assert_called_once()


@pytest.mark.parametrize("role", ["api-admin", "api-lan"])
@pytest.mark.parametrize("custom", [False, True])
def test_api_stop_file_uses_the_library_root(tmp_path, monkeypatch, role, custom):
    import sys
    from threading import Thread
    from unittest.mock import patch

    from app.core.config import Config
    from app.desktop import roles

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [])
    monkeypatch.setenv("GULUNOTE_LAN_BIND", "127.0.0.2")
    monkeypatch.delenv("GULUNOTE_BIND", raising=False)
    monkeypatch.setenv("GULUNOTE_PORT", "8430")
    if custom:
        monkeypatch.setenv("GULUNOTE_LAN_PORT", "8431")
    else:
        monkeypatch.delenv("GULUNOTE_LAN_PORT", raising=False)
    if custom:
        monkeypatch.setenv("GULUNOTE_DATA_ROOT", "有空 格的目录")
    else:
        monkeypatch.delenv("GULUNOTE_DATA_ROOT", raising=False)
    runtime = Config.load().root / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "api-stop.json").write_text('{"action":"stop"}')
    server = Mock(should_exit=False)
    monkeypatch.setitem(sys.modules, "uvicorn", Mock(Server=Mock(return_value=server)))
    # Run the watcher synchronously. The existing stop request must win on its first check.
    with patch.object(Thread, "start", Thread.run), patch("time.sleep", side_effect=AssertionError):
        roles.main([role])
    assert server.should_exit is True
    admin = role == "api-admin"
    sys.modules["uvicorn"].Config.assert_called_once_with(
        "app.main:admin" if admin else "app.main:lan",
        factory=True, access_log=False, proxy_headers=False,
        host="127.0.0.1" if admin else "127.0.0.2",
        port=8430 if admin or not custom else 8431,
    )
