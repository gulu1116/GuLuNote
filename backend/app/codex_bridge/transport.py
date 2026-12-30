"""Shared JSON framing and the Windows byte-pipe transport. Win32 imports stay local."""

import json
import struct
import threading
import time

MAX_BRIDGE_BYTES = 2_000_000
_CHUNK = 65536
_LENGTH = struct.Struct("!I")


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _read(handle, size, deadline):
    import pywintypes
    import win32file

    content = bytearray()
    while len(content) < size:
        if time.monotonic() > deadline:
            raise TimeoutError("Pipe read timed out")
        try:
            _, part = win32file.ReadFile(handle, min(_CHUNK, size - len(content)))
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
    length = _LENGTH.unpack(_read(handle, _LENGTH.size, deadline))[0]
    if not 0 < length <= MAX_BRIDGE_BYTES:
        raise ValueError("Invalid pipe frame size")
    return json.loads(_read(handle, length, deadline))


def _send(handle, value):
    import pywintypes
    import win32file

    body = value if isinstance(value, bytes) else encode(value)
    if not 0 < len(body) <= MAX_BRIDGE_BYTES:
        raise ValueError("Invalid pipe response size")
    split = _CHUNK - _LENGTH.size
    first = _LENGTH.pack(len(body)) + body[:split]
    deadline = time.monotonic() + 10
    for data in memoryview(first), memoryview(body)[split:]:
        while data:
            if time.monotonic() > deadline:
                raise TimeoutError("Pipe write timed out")
            try:
                _, sent = win32file.WriteFile(handle, data[:_CHUNK].tobytes())
            except pywintypes.error as exc:
                if exc.winerror not in {232, 536}:
                    raise
                sent = 0
            if not sent:
                time.sleep(0.01)
            data = data[sent:]


def _check_server(handle):
    import ctypes as C
    from ctypes import wintypes as W
    import win32api
    import win32con
    import win32security as security

    kernel = C.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetNamedPipeServerProcessId
    query.argtypes, query.restype = [W.HANDLE, C.POINTER(W.DWORD)], W.BOOL
    pid = W.DWORD()
    if not query(int(handle), C.byref(pid)):
        raise C.WinError(C.get_last_error())
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [W.DWORD, W.BOOL, W.DWORD], W.HANDLE
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if not process:
        raise C.WinError(C.get_last_error())
    tokens = []
    try:
        for source in (process, win32api.GetCurrentProcess()):
            tokens.append(security.OpenProcessToken(source, win32con.TOKEN_QUERY))
        owners = [security.GetTokenInformation(token, security.TokenUser)[0] for token in tokens]
        lowbox, size = W.DWORD(), W.DWORD()
        info = C.WinDLL("advapi32", use_last_error=True).GetTokenInformation
        info.argtypes, info.restype = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)], W.BOOL
        if not info(int(tokens[0]), 29, C.byref(lowbox), 4, C.byref(size)):
            raise C.WinError(C.get_last_error())
        if owners[0] != owners[1] or lowbox.value:
            raise PermissionError("Codex pipe server identity does not match the local owner")
    finally:
        for token in tokens:
            win32api.CloseHandle(token)
        win32api.CloseHandle(process)


def pipe_call(name, data, timeout):
    import pywintypes
    import win32con
    import win32file
    import win32pipe

    handle = None
    try:
        win32pipe.WaitNamedPipe(name, min(int(timeout * 1000), 10_000))
        # Identification only: a pipe server must never borrow the client's token.
        handle = win32file.CreateFile(name, win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                                     0, None, win32con.OPEN_EXISTING, 0x110000, None)
        _check_server(handle)
        win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_NOWAIT, None, None)
        _send(handle, data)
        return _receive(handle, timeout)
    except pywintypes.error as exc:
        raise OSError(exc.winerror, "Local AI pipe connection failed") from None
    finally:
        if handle is not None:
            win32file.CloseHandle(handle)


def serve_pipe(name, manager):
    import pywintypes
    import win32file
    import win32pipe
    import win32security
    from app.platform.processes import current_user_sid

    identity = win32security.ConvertSidToStringSid(current_user_sid())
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

    def listener(*, first=False):
        return win32pipe.CreateNamedPipe(
            name, win32pipe.PIPE_ACCESS_DUPLEX | (0x80000 if first else 0),
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | 8,
            17, MAX_BRIDGE_BYTES + _LENGTH.size, MAX_BRIDGE_BYTES + _LENGTH.size, 10_000, security,
        )

    # Fail if a foreign server already owns the name. Always create the next
    # listener before releasing the accepted one, so the protected name has no gap.
    handle = listener(first=True)
    try:
        while True:
            slots.acquire()
            try:
                win32pipe.ConnectNamedPipe(handle, None)
            except pywintypes.error as exc:
                if exc.winerror in {109, 232, 233}:
                    # A client may close after CreateFile but before this accept.
                    # Keep ownership of the name while replacing that instance.
                    try:
                        previous, handle = handle, listener()
                        win32file.CloseHandle(previous)
                    finally:
                        slots.release()
                    continue
                if exc.winerror != 535:
                    slots.release()
                    raise
            try:
                following = listener()
            except BaseException:
                slots.release()
                raise
            threading.Thread(target=handle_call, args=(handle,), daemon=True).start()
            handle = following
    finally:
        win32file.CloseHandle(handle)
