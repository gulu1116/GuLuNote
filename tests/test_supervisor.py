"""The local supervisor must release its own children and instance lock on every exit."""

import json
import signal
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.platform import locks
from app.supervisor import lan, main as supervisor


@pytest.mark.parametrize("exit_at", ["api", "worker", "tick", "request", "child", "signal"])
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
        children[role] = child
        return child

    ticks = 0

    def tick(listener):
        nonlocal ticks
        ticks += 1
        assert ticks == 1
        if exit_at == "tick":
            raise OSError("tick failed")
        if exit_at == "request":
            (runtime / "stop-request.json").write_text('{"action": "stop"}')
        elif exit_at == "signal":
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        else:
            pytest.fail("unexpected supervisor loop")

    monkeypatch.setattr(supervisor, "subprocess", SimpleNamespace(Popen=launch, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(supervisor, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(lan.LANListeners, "tick", tick)
    if exit_at in {"api", "worker", "tick"}:
        with pytest.raises(OSError, match="cannot start|tick failed"):
            supervisor.main()
    else:
        with pytest.raises(SystemExit) as stopped:
            supervisor.main()
        assert stopped.value.code == (1 if exit_at == "child" else 0)
    expected = {"api": [], "worker": ["api-admin"]}.get(exit_at, ["api-admin", "worker"])
    assert list(children) == expected
    for child in children.values():
        assert child.wait.called
    assert not pid.exists()
    assert json.loads((runtime / "lan-status.json").read_text())["state"] == "disabled"
    with (runtime / "instance.lock").open("a") as lock:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
