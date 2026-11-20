"""A shared presence handle lets Setup detect active users without reading data."""

from contextlib import contextmanager
import os

NAME = r"Global\GuLuNote-Runtime-1E3927AF-4406-4216-A746-191C984A8122"


@contextmanager
def installed_runtime():
    if os.name != "nt":
        yield
        return
    import pywintypes
    import win32api
    import win32con
    import win32event
    import win32security

    try:
        handle = win32event.OpenMutex(win32con.SYNCHRONIZE, False, NAME)
    except pywintypes.error as exc:
        if exc.winerror != 2:
            raise
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        # Presence is public; no user data is stored in this object. Other
        # sessions need only SYNCHRONIZE to retain/check the shared handle.
        attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "D:P(A;;GA;;;SY)(A;;GA;;;OW)(A;;0x00100000;;;WD)", 1,
        )
        try:
            handle = win32event.CreateMutex(attributes, False, NAME)
        except pywintypes.error as race:
            if race.winerror != 5:
                raise
            handle = win32event.OpenMutex(win32con.SYNCHRONIZE, False, NAME)
    try:
        yield
    finally:
        win32api.CloseHandle(handle)
