"""Installer-owned Windows helper for scoped inbound OAuth callbacks.

No pipe, web endpoint, command, SID or address is accepted from the application.
Only running, installed Codex images with our capability obtain inbound loopback.
Outbound loopback exemptions are never added. Children are owned by a kill job.
"""

import ctypes as C
from ctypes import wintypes as W
import json
from pathlib import Path, PureWindowsPath
import re
import socket
import subprocess
import time

from app.desktop.isolation import capability_bytes, prepare
from app.infrastructure.runtime_gate import atomic_json
from app.platform.processes import ProcessTree

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?")


def trusted_image(image, root):
    try:
        parts = PureWindowsPath(image).relative_to(PureWindowsPath(root) / "versions").parts
    except ValueError:
        return False
    return len(parts) == 4 and bool(VERSION.fullmatch(parts[0])) and [p.lower() for p in parts[1:]] == ["_internal", "codex", "codex.exe"]


class _SidAttributes(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("attributes", W.DWORD)]


class _Groups(C.Structure):
    _fields_ = [("count", W.DWORD), ("groups", _SidAttributes * 1)]


def _token_value(token, kind):
    function = C.WinDLL("advapi32", use_last_error=True).GetTokenInformation
    function.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    function.restype = W.BOOL
    size = W.DWORD()
    function(int(token), kind, None, 0, C.byref(size))
    if not 0 < size.value <= 65536:
        raise RuntimeError("Invalid Windows token information size")
    value = C.create_string_buffer(size.value)
    if not function(int(token), kind, value, size, C.byref(size)):
        raise C.WinError(C.get_last_error())
    return value


def _sid(pointer):
    import win32security as security

    length = C.WinDLL("advapi32").GetLengthSid
    length.argtypes, length.restype = [C.c_void_p], W.DWORD
    return security.SID(C.string_at(pointer, length(pointer)))


def identities(root):
    import win32api
    import pywintypes
    import win32process
    import win32security as security

    kernel = C.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [W.DWORD, W.BOOL, W.DWORD], W.HANDLE
    query = kernel.QueryFullProcessImageNameW
    query.argtypes, query.restype = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)], W.BOOL
    expected = security.SID(capability_bytes())
    found = {}
    for pid in win32process.EnumProcesses():
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            name, size = C.create_unicode_buffer(32768), W.DWORD(32768)
            if not query(handle, 0, name, C.byref(size)) or not trusted_image(name.value, root):
                continue
            token = security.OpenProcessToken(handle, 8)
            try:
                if not W.DWORD.from_buffer(_token_value(token, 29)).value:
                    continue
                groups = _token_value(token, 30)
                count = W.DWORD.from_buffer(groups).value
                if count > 128 or _Groups.groups.offset + count * C.sizeof(_SidAttributes) > len(groups):
                    continue
                entries = [_SidAttributes.from_buffer(groups, _Groups.groups.offset + i * C.sizeof(_SidAttributes)) for i in range(count)]
                if not any(_sid(entry.sid) == expected and entry.attributes & 4 for entry in entries):
                    continue
                package = _token_value(token, 31)
                sid = security.ConvertSidToStringSid(_sid(C.c_void_p.from_buffer(package).value))
                if re.fullmatch(r"S-1-15-2-(?:[0-9]+-){6}[0-9]+", sid):
                    found.setdefault(sid, []).append(pid)
            finally:
                win32api.CloseHandle(token)
        except (OSError, RuntimeError, pywintypes.error):
            continue
        finally:
            win32api.CloseHandle(handle)
    return found


def host_ready(binary):
    binary = Path(binary).resolve()
    if len(binary.parents) < 5 or not trusted_image(binary, binary.parents[4]):
        return False
    try:
        value = json.loads((binary.parents[4] / "isolation-host/status.json").read_text(encoding="utf-8"))
        return value.get("ready") is True and abs(time.time() - value["heartbeat"]) < 5
    except (OSError, ValueError, KeyError, TypeError):
        return False


def wait_ready(binary, pid, package_sid, timeout=15):
    binary = Path(binary).resolve()
    if len(binary.parents) < 5:
        raise RuntimeError("Codex 程序不在安装目录内，请修复安装")
    root = binary.parents[4]
    if not trusted_image(binary, root):
        raise RuntimeError("Codex 程序不在安装目录内，请修复安装")
    state = root / "isolation-host/status.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = json.loads(state.read_text(encoding="utf-8"))
            if (value.get("ready") and abs(time.time() - value["heartbeat"]) < 5
                    and value.get("processes", {}).get(str(pid)) == package_sid):
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.1)
    raise RuntimeError("Windows AI 隔离组件未就绪，请使用本版安装包修复安装")


def callback_owner():
    """Return one localhost callback owner, or -1 for conflicting IPv4/IPv6 owners."""
    query = C.WinDLL("iphlpapi").GetExtendedTcpTable
    query.argtypes = [C.c_void_p, C.POINTER(W.DWORD), W.BOOL, W.ULONG, C.c_int, W.ULONG]
    query.restype = W.DWORD
    owners = set()
    # OWNER_PID_LISTENER rows: TCP4=24 bytes, TCP6=56 bytes.
    for family, row_size, port_offset, pid_offset in ((2, 24, 8, 20), (23, 56, 20, 52)):
        size = W.DWORD()
        query(None, C.byref(size), False, family, 3, 0)
        if not 0 < size.value <= 4_000_000:
            continue
        buffer = C.create_string_buffer(size.value)
        if query(buffer, C.byref(size), False, family, 3, 0):
            continue
        count = W.DWORD.from_buffer(buffer).value
        if 4 + count * row_size > len(buffer):
            continue
        for index in range(count):
            offset = 4 + index * row_size
            port = W.DWORD.from_buffer(buffer, offset + port_offset).value
            if socket.ntohs(port & 0xffff) == 1455:
                owners.add(W.DWORD.from_buffer(buffer, offset + pid_offset).value)
    return next(iter(owners)) if len(owners) == 1 else -1 if owners else None


def callback_ready(pid):
    # The installed helper observes the listener and grants inbound traffic only
    # while this exact Codex process owns the single official callback port.
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if callback_owner() != pid:
            return False
        try:
            with socket.create_connection(("127.0.0.1", 1455), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _publish(path, value):
    import win32security as security

    atomic_json(path, value)
    # This file contains readiness/PIDs only. Users may read it, but only the
    # installer and SYSTEM may write; ordinary private JSON uses a different ACL.
    descriptor = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)", 1
    )
    security.SetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
        security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, descriptor.GetSecurityDescriptorDacl(), None)


def run(root):
    from app.platform import locks
    import win32api

    directory = root / "isolation-host"
    directory.mkdir(exist_ok=True)
    tree = ProcessTree()
    helpers = {}
    started = {}
    state = directory / "status.json"
    try:
        with (directory / "host.lock").open("a") as lock:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
            prepare()
            check = str(Path(win32api.GetSystemDirectory()) / "CheckNetIsolation.exe")
            while not (directory / "stop.json").exists():
                active = identities(root)
                # CheckNetIsolation uses one global WFP provider: concurrent -is
                # processes fail with FWPM_E_ALREADY_EXISTS. Only one process can
                # own port 1455, so bind the sole helper to that verified listener.
                owner = callback_owner()
                wanted = {sid for sid, pids in active.items() if owner in pids}
                for sid in list(helpers):
                    process = helpers[sid]
                    if sid not in wanted or process.poll() is not None:
                        if process.poll() is None:
                            process.terminate()
                            process.wait(timeout=5)
                        del helpers[sid]
                        started.pop(sid, None)
                for sid in wanted - helpers.keys():
                    helpers[sid] = tree.popen([check, "LoopbackExempt", "-is", "-p=" + sid],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=0x08000000)
                    started[sid] = time.monotonic()
                ready = {str(owner): sid for sid in wanted if sid in helpers and helpers[sid].poll() is None and time.monotonic() - started[sid] >= 0.5}
                processes = {str(pid): sid for sid, pids in active.items() for pid in pids}
                _publish(state, {"ready": True, "heartbeat": time.time(), "processes": processes, "callbacks": ready})
                time.sleep(0.25)
    finally:
        tree.close()
        _publish(state, {"ready": False, "heartbeat": time.time(), "processes": {}, "callbacks": {}})


def main(argv=None):
    import argparse
    import sys
    import win32com.shell.shell as shell

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "run", "remove"])
    parser.add_argument("--app-root", type=Path)
    args = parser.parse_args(argv)
    if not shell.IsUserAnAdmin():
        raise RuntimeError("AI 隔离组件只能由安装器或系统任务维护")
    root = (args.app_root or Path(sys.executable).parents[2]).resolve()
    directory = root / "isolation-host"
    if directory.is_symlink() or directory.is_junction():
        raise RuntimeError("AI 隔离组件状态目录不能是目录联接")
    directory.mkdir(exist_ok=True)
    if args.action == "run":
        (directory / "stop.json").unlink(missing_ok=True)
        run(root)
    else:
        prepare(remove=args.action == "remove")


if __name__ == "__main__":
    main()
