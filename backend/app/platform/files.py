"""Private paths and durable, same-volume publication of completed files."""

from hashlib import sha256
from pathlib import Path
import os
import time
from typing import NamedTuple
from uuid import uuid4


class FileFingerprint(NamedTuple):
    size: int
    sha256: str


def stream_fingerprint(stream, *, size_hint=256 * 1024, write=None):
    """Hash and optionally copy each chunk before reusing its buffer."""
    size, checksum = 0, sha256()
    # The hint only sizes the buffer. A truncated or extended file must still be read to EOF.
    buf = memoryview(bytearray(min(256 * 1024, max(16 * 1024, size_hint))))
    while n := stream.readinto(buf):
        size += n
        chunk = buf[:n]
        checksum.update(chunk)
        if write is not None:
            write(chunk)
    return FileFingerprint(size, checksum.hexdigest())


def file_sha256(path):
    with path.open("rb") as stream:
        return stream_fingerprint(stream).sha256


def restrict_private_path(path):
    path = Path(path)
    if os.name != "nt":
        path.chmod(0o700 if path.is_dir() else 0o600)
        return
    import ntsecuritycon
    import win32security
    from .processes import current_user_sid

    sid = current_user_sid()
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
