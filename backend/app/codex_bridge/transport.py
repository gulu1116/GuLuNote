"""Windows-only private byte-pipe transport. Linux retains its Unix HTTP socket."""

import json
import struct
import threading
import time

MAX_BYTES = 256_000


def _read(handle, size, deadline):
    import pywintypes
    import win32file

    content = bytearray()
    while len(content) < size:
        if time.monotonic() > deadline:
            raise TimeoutError("Pipe read timed out")
        try:
            _, part = win32file.ReadFile(handle, min(65536, size - len(content)))
        except pywintypes.error as exc:
            if exc.winerror in {232, 536}:
                time.sleep(0.01)
                continue
            raise
        if not part:
            time.sleep(0.01)
            continue
        content.extend(part)
    return bytes(content)


def _receive(handle, timeout):
    deadline = time.monotonic() + timeout
    length = struct.unpack("!I", _read(handle, 4, deadline))[0]
    if not 0 < length <= MAX_BYTES:
        raise ValueError("Invalid pipe frame size")
    return json.loads(_read(handle, length, deadline))


def _send(handle, value):
    import win32file

    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    if not 0 < len(body) <= MAX_BYTES:
        raise ValueError("Invalid pipe response size")
    data = memoryview(struct.pack("!I", len(body)) + body)
    deadline = time.monotonic() + 10
    while data:
        _, sent = win32file.WriteFile(handle, data.tobytes())
        if not sent:
            if time.monotonic() > deadline:
                raise TimeoutError("Pipe write timed out")
            time.sleep(0.01)
        data = data[sent:]


def pipe_call(name, data, timeout):
    import win32con
    import win32file
    import win32pipe

    win32pipe.WaitNamedPipe(name, min(int(timeout * 1000), 10_000))
    handle = win32file.CreateFile(name, win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0, None, win32con.OPEN_EXISTING, 0, None)
    try:
        win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_NOWAIT, None, None)
        _send(handle, data)
        return _receive(handle, timeout)
    finally:
        win32file.CloseHandle(handle)


def serve_pipe(name, manager):
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32pipe
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        win32api.CloseHandle(token)
    identity = win32security.ConvertSidToStringSid(sid)
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;GA;;;SY)(A;;GA;;;{identity})", 1
    )
    slots = threading.BoundedSemaphore(16)

    def handle_call(handle):
        from .protocol import BridgeError

        try:
            win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_NOWAIT, None, None)
            request = _receive(handle, 10)
            if not isinstance(request, dict):
                raise ValueError("Request must be an object")
            try:
                payload = {"data": manager.call(request)}
            except BridgeError as exc:
                payload = {"error": exc.code}
            _send(handle, payload)
        except Exception:
            try:
                _send(handle, {"error": "CODEX_UNAVAILABLE"})
            except Exception:
                pass
        finally:
            win32file.CloseHandle(handle)
            slots.release()

    while True:
        slots.acquire()
        handle = win32pipe.CreateNamedPipe(
            name, win32pipe.PIPE_ACCESS_DUPLEX,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | 8,
            17, MAX_BYTES + 4, MAX_BYTES + 4, 10_000, security,
        )
        try:
            win32pipe.ConnectNamedPipe(handle, None)
        except pywintypes.error as exc:
            if exc.winerror != 535:  # Client connected between create and connect.
                win32file.CloseHandle(handle)
                slots.release()
                raise
        threading.Thread(target=handle_call, args=(handle,), daemon=True).start()
