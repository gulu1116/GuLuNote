"""Exercise real framing with large Unicode contexts and an account-free health check."""

import json
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.codex_bridge.transport import MAX_BRIDGE_BYTES
from app.codex_bridge.server import Handler, Manager


def payload():
    return {"library_id": str(uuid4()), "library_epoch": str(uuid4()), "provider_id": str(uuid4()),
            "request_id": str(uuid4()), "action": "invoke", "model": "synthetic",
            "messages": [{"role": "user", "content": "中文上下文" * 24000}]}


def test_preview_keeps_http_and_pipe_bytes_separate(monkeypatch):
    from app.modules.ai import codex

    data = payload()
    data["messages"].append({"role": "user", "content": '中🥟\\\n"\u0000'})
    monkeypatch.setattr(codex, "os", SimpleNamespace(name="nt"))
    assert codex.wire(data) == json.dumps(data, ensure_ascii=False).encode()
    monkeypatch.setattr(codex, "os", SimpleNamespace(name="posix"))
    assert codex.wire(data) == httpx.Request("POST", "http://codex/call", json=data).content
    with pytest.raises(ValueError):
        codex.wire({"invalid": float("nan")})


def test_large_unicode_context_crosses_the_real_http_frame_without_truncation(tmp_path):
    calls = []

    class Client:
        closed = False
        login = None
        turn_lock = threading.Lock()

        def __init__(self, path):
            pass

        def answer(self, model, messages, cancelled):
            calls.append(messages[0]["content"])
            return {"answer": "accepted", "citations": []}

        def close(self):
            pass

    manager = Manager(tmp_path, factory=Client)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.manager = manager
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        data = payload()
        body = json.dumps(data, ensure_ascii=False).encode()
        assert 256000 < len(body) < MAX_BRIDGE_BYTES
        with httpx.Client(trust_env=False, timeout=5) as client:
            result = client.post(f"http://127.0.0.1:{server.server_port}/call", content=body)
        assert result.status_code == 200 and result.json()["data"]["answer"] == "accepted"
        assert calls == [data["messages"][0]["content"]]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        manager.close()


def test_pipe_frames_preserve_lengths_at_chunk_and_payload_limits(monkeypatch):
    import struct
    from app.codex_bridge import transport

    frame = bytearray()

    def write(handle, part):
        assert 0 < len(part) <= 65536
        frame.extend(part)
        return 0, len(part)

    def read(handle, size):
        end = min(size, 16383)
        piece = bytes(frame[:end])
        del frame[:end]
        return 0, piece

    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=OSError))
    monkeypatch.setitem(sys.modules, "win32file", SimpleNamespace(ReadFile=read, WriteFile=write))
    for length in (65531, 65532, 65533, MAX_BRIDGE_BYTES):
        body = b'"' + b'x' * (length - 2) + b'"'
        transport._send(None, body)
        assert frame[:4] == struct.pack("!I", length)
        assert transport._receive(None, 2) == json.loads(body)
        assert not frame
    transport._send(None, {"action": "health"})
    assert transport._receive(None, 2) == {"action": "health"}
    for length in (0, MAX_BRIDGE_BYTES + 1):
        with pytest.raises(ValueError):
            transport._send(None, b"x" * length)
        assert not frame
        frame.extend(struct.pack("!I", length))
        with pytest.raises(ValueError):
            transport._receive(None, 2)
        assert not frame


def test_windows_pipe_writes_the_bytes_checked_before_handoff(monkeypatch):
    from app.codex_bridge import transport
    from app.modules.ai import codex

    frame, approved = bytearray(), []
    messages = [{"role": "user", "content": "中文\n" * 20000}]

    def write(handle, part):
        # Short writes must not cause the transport to reconstruct the original request.
        frame.extend(part[:8191])
        return 0, min(len(part), 8191)

    def pipe(name, value, timeout):
        transport._send(None, value)
        return {"data": {"answer": "ok"}}

    def handoff(content):
        approved.append(content)
        messages[0]["content"] = "edited after review"

    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=OSError))
    monkeypatch.setitem(sys.modules, "win32file", SimpleNamespace(WriteFile=write))
    monkeypatch.setattr(transport, "pipe_call", pipe)
    monkeypatch.setattr(codex, "os", SimpleNamespace(name="nt", environ={"GULUNOTE_CODEX_PIPE": "test"}))
    result = codex.call(None, "lib", "provider", "invoke", _authorize=handoff, messages=messages)
    assert result == {"answer": "ok"} and len(approved) == 1
    assert int.from_bytes(frame[:4], "big") == len(frame) - 4
    assert frame[4:] == approved[0]


def test_completed_bridge_timeout_is_not_a_reason_to_keep_polling(monkeypatch):
    from app.modules.ai import codex

    calls, polls = [], []

    def interrupted(*args, **kwargs):
        calls.append(args[3])
        raise TimeoutError("authorization timed out")

    def valid():
        polls.append(True)
        assert len(polls) <= 1, "kept polling a failed request"
        return True

    monkeypatch.setattr(codex, "call", interrupted)
    with pytest.raises(TimeoutError, match="authorization timed out"):
        codex.invoke(None, "library", "epoch", {"id": "p", "model": "m"}, "turn", [], valid)
    assert calls == ["invoke"] and not polls


@pytest.mark.parametrize("cancel", [True, False])
def test_pending_bridge_is_polled_and_cancelled_only_on_lost_access(monkeypatch, cancel):
    from app.core.errors import Problem
    from app.modules.ai import codex

    release, calls = threading.Event(), []

    def bridge(config, library_id, provider_id, action, **values):
        calls.append((action, library_id, provider_id, values["request_id"], values["library_epoch"]))
        if action == "cancel":
            release.set()
        else:
            assert release.wait(5)
            return {"answer": "ok"}

    def valid():
        if not cancel:
            release.set()
        return not cancel

    monkeypatch.setattr(codex, "call", bridge)
    args = (None, "library", "epoch", {"id": "p", "model": "m"}, "turn", [], valid)
    if cancel:
        with pytest.raises(Problem) as exc:
            codex.invoke(*args)
        assert exc.value.code == "AI_CANCELLED" and exc.value.status == 409
    else:
        assert codex.invoke(*args) == {"answer": "ok"}
    assert calls == [(action, "library", "p", "turn", "epoch")
                     for action in (["invoke", "cancel"] if cancel else ["invoke"])]


def test_bridge_health_never_creates_an_account_or_reads_authorization(tmp_path):
    def forbidden(path):
        raise AssertionError("A health check must not create an account")

    manager = Manager(tmp_path, factory=forbidden)
    assert manager.call({"action": "health"}) == {"ready": True, "version": "0.163.0"}
    assert not manager.clients


def test_context_over_the_bound_has_a_specific_user_error(tmp_path):
    from app.core.errors import Problem
    from app.modules.ai.codex import call

    with pytest.raises(Problem) as error:
        call(SimpleNamespace(root=tmp_path), str(uuid4()), str(uuid4()), "invoke",
             messages=[{"role": "user", "content": "汉" * MAX_BRIDGE_BYTES}])
    assert error.value.code == "PROVIDER_CONTEXT_LIMIT"


@pytest.mark.skipif(os.name == "nt", reason="Native Linux Codex socket")
def test_native_codex_custom_directory_and_explicit_socket(monkeypatch, tmp_path):
    from app.codex_bridge.server import UnixServer
    from app.modules.ai.codex import call

    with TemporaryDirectory() as ipc:
        path = Path(ipc) / "bridge.sock"
        with UnixServer(str(path), Handler) as server:
            server.manager = SimpleNamespace(call=lambda data: {"action": data["action"]})
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                config = SimpleNamespace(root=tmp_path)
                monkeypatch.delenv("GULUNOTE_CODEX_SOCKET", raising=False)
                monkeypatch.setenv("GULUNOTE_CODEX_IPC", ipc)
                assert call(config, "lib", "provider", "status") == {"action": "status"}
                monkeypatch.setenv("GULUNOTE_CODEX_SOCKET", str(path))
                monkeypatch.setenv("GULUNOTE_CODEX_IPC", str(tmp_path))
                assert call(config, "lib", "provider", "models") == {"action": "models"}
            finally:
                server.shutdown()
                thread.join(timeout=2)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows named-pipe framing")
def test_large_unicode_pipe_frame_and_exclusive_server_name():
    from app.codex_bridge.transport import pipe_call
    from app.platform.processes import ProcessTree

    name = r"\\.\pipe\GuLuNote-Test-" + uuid4().hex
    script = """import sys
from app.codex_bridge.transport import serve_pipe
class Manager:
 def call(self,data):return {'characters':len(data['messages'][0]['content'])}
try:serve_pipe(sys.argv[1],Manager())
except Exception as error:sys.exit(17 if getattr(error, "winerror", None)==5 else 98)
"""
    tree = ProcessTree()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    try:
        process = tree.popen([sys.executable, "-c", script, name], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        import time

        deadline = time.monotonic() + 10
        while True:
            try:
                response = pipe_call(name, payload(), 5)
                break
            except OSError:
                assert process.poll() is None
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        assert response["data"]["characters"] == 120000
        # The second creator must fail instead of joining somebody else's pipe.
        duplicate = tree.run([sys.executable, "-c", script, name], env=env,
                             capture_output=True, timeout=5)
        assert duplicate.returncode == 17
    finally:
        tree.close()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows pre-accept client disconnect")
def test_pipe_survives_client_disconnect_before_accept(tmp_path):
    import time
    import win32con
    import win32file
    from app.codex_bridge.transport import pipe_call
    from app.platform.processes import ProcessTree

    name = r"\\.\pipe\GuLuNote-Abandoned-" + uuid4().hex
    ready, resume = tmp_path / "ready", tmp_path / "resume"
    script = """import sys,time
from pathlib import Path
import win32pipe
from app.codex_bridge.transport import serve_pipe
original=win32pipe.ConnectNamedPipe
first=True
def delayed(handle,overlapped):
 global first
 if first:
  first=False
  Path(sys.argv[2]).write_text('listening')
  while not Path(sys.argv[3]).exists():time.sleep(.01)
 return original(handle,overlapped)
win32pipe.ConnectNamedPipe=delayed
class Manager:
 def call(self,data):return {'ready':True}
serve_pipe(sys.argv[1],Manager())
"""
    tree = ProcessTree()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    try:
        process = tree.popen([sys.executable, "-c", script, name, str(ready), str(resume)],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(.02)
        handle = win32file.CreateFile(name, win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                                      0, None, win32con.OPEN_EXISTING, 0x110000, None)
        win32file.CloseHandle(handle)
        resume.write_text("client disconnected")
        # The genuine ERROR_NO_DATA must leave a healthy, exclusively owned server.
        deadline = time.monotonic() + 5
        while True:
            try:
                assert pipe_call(name, {"action": "health"}, 2)["data"]["ready"]
                break
            except OSError:
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(.02)
        assert pipe_call(name, {"action": "health"}, 2)["data"]["ready"]
    finally:
        tree.close()
