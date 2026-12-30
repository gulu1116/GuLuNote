"""Advisory shared/exclusive locks with the same byte range in every process."""

from contextlib import contextmanager
import os

LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8


@contextmanager
def try_exclusive(path):
    """Hold a nonblocking exclusive lock for the block. Only contention yields False."""
    with path.open("a") as handle:
        try:
            flock(handle, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def flock(file, operation):
    if os.name != "nt":
        import fcntl

        return fcntl.flock(file, operation)
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(file.fileno()))
    overlap = Overlapped()
    if operation == LOCK_UN:
        result = kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlap))
    else:
        flags = (2 if operation & LOCK_EX else 0) | (1 if operation & LOCK_NB else 0)
        result = kernel.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(overlap))
    if not result:
        error = ctypes.get_last_error()
        if error in {33, 158}:
            raise BlockingIOError(error, "File is locked")
        raise ctypes.WinError(error)
