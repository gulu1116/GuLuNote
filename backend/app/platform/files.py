"""Private paths and durable, same-volume publication of completed files."""

from hashlib import file_digest
from pathlib import Path
import os
import time
from uuid import uuid4


def file_sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def restrict_private_path(path):
    path = Path(path)
    if os.name != "nt":
        path.chmod(0o700 if path.is_dir() else 0o600)
        return
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        win32api.CloseHandle(token)
    system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
    acl = win32security.ACL()
    flags = 3 if path.is_dir() else 0  # Inherit to files and directories.
    for principal in (sid, system):
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, principal)
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl, None,
    )


def sync_directory(path):
    if os.name == "nt":
        # Windows publication uses MOVEFILE_WRITE_THROUGH below. Recovery also
        # verifies journals/content; POSIX directory fsync is not available here.
        return
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_replace(source, destination):
    source, destination = Path(source), Path(destination)
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        move.restype = wintypes.BOOL
        for attempt in range(20):
            if move(str(source), str(destination), 0x1 | 0x8):
                return
            error = ctypes.get_last_error()
            if error not in {5, 32, 33} or attempt == 19:
                raise ctypes.WinError(error)
            time.sleep(0.05)
    else:
        os.replace(source, destination)
        sync_directory(destination.parent)
        if source.parent != destination.parent:
            sync_directory(source.parent)


def durable_write(path, content):
    path = Path(path)
    created = []
    parent = path.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as file:
            restrict_private_path(temp)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        durable_replace(temp, path)
        for directory in dict.fromkeys(p.parent for p in created):
            sync_directory(directory)
    finally:
        temp.unlink(missing_ok=True)
