"""Narrow Windows object-query capability; no knowledge-base file access.

Kernel-object ACLs are volatile. The installer-owned host reapplies this grant
at boot and removes only its exact ACEs on uninstall. See MXC issue 694.
"""

import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
from functools import lru_cache
import hashlib
from pathlib import Path

CAPABILITY = "GuLuNote.Codex.PathQuery.v1"


def profile_name(directory):
    return "GuLuNote.Codex." + hashlib.sha256(str(Path(directory).resolve()).encode()).hexdigest()[:24]


@lru_cache(maxsize=1)
def capability_bytes():
    import win32security as security

    derive = C.WinDLL("kernelbase", use_last_error=True).DeriveCapabilitySidsFromName
    array = C.POINTER(C.c_void_p)
    derive.argtypes = [W.LPCWSTR, C.POINTER(array), C.POINTER(W.DWORD), C.POINTER(array), C.POINTER(W.DWORD)]
    derive.restype = W.BOOL
    groups, capabilities = array(), array()
    group_count, count = W.DWORD(), W.DWORD()
    if not derive(CAPABILITY, C.byref(groups), C.byref(group_count), C.byref(capabilities), C.byref(count)):
        raise C.WinError(C.get_last_error())
    length = C.WinDLL("advapi32").GetLengthSid
    length.argtypes, length.restype = [C.c_void_p], W.DWORD
    free = C.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = [C.c_void_p], C.c_void_p
    try:
        if count.value != 1:
            raise RuntimeError("Unexpected Windows capability identity")
        return bytes(security.SID(C.string_at(capabilities[0], length(capabilities[0]))))
    finally:
        for values, size in ((groups, group_count.value), (capabilities, count.value)):
            for index in range(size):
                free(values[index])
            free(values)


class _Unicode(C.Structure):
    _fields_ = [("length", W.USHORT), ("maximum", W.USHORT), ("buffer", W.LPWSTR)]


class _Attributes(C.Structure):
    _fields_ = [("length", W.ULONG), ("root", W.HANDLE), ("name", C.POINTER(_Unicode)),
                ("flags", W.ULONG), ("security", C.c_void_p), ("qos", C.c_void_p)]


def _objects():
    import win32api
    import win32file

    values = [(r"\GLOBAL??", "directory", 0x20003)]  # QUERY, TRAVERSE, READ_CONTROL
    for drive in win32api.GetLogicalDriveStrings().split("\0"):
        if drive and win32file.GetDriveType(drive) == 3:
            values.append(("\\GLOBAL??\\" + drive[:2], "link", 0x20001))
    return [*values, (r"\GLOBAL??\MountPointManager", "link", 0x20001),
            (r"\\.\MountPointManager", "device", 0x120089)]  # FILE_GENERIC_READ


@contextmanager
def _open(path, kind):
    import win32api
    import win32file

    if kind == "device":
        handle = win32file.CreateFile(path, 0x60000, 7, None, 3, 0, None)
    else:
        text = C.create_unicode_buffer(path)
        name = _Unicode(len(path.encode("utf-16-le")), C.sizeof(text), C.cast(text, W.LPWSTR))
        attributes = _Attributes(C.sizeof(_Attributes), None, C.pointer(name), 0x40, None, None)
        dll = C.WinDLL("ntdll")
        function = getattr(dll, "NtOpenDirectoryObject" if kind == "directory" else "NtOpenSymbolicLinkObject")
        function.argtypes, function.restype = [C.POINTER(W.HANDLE), W.ULONG, C.POINTER(_Attributes)], C.c_long
        value = W.HANDLE()
        result = function(C.byref(value), 0x60000, C.byref(attributes))
        if result < 0:
            convert = dll.RtlNtStatusToDosError
            convert.argtypes, convert.restype = [C.c_long], W.ULONG
            raise C.WinError(convert(result))
        handle = value.value
    try:
        yield handle
    finally:
        win32api.CloseHandle(handle)


def prepare(*, remove=False):
    import win32security as security

    sid = security.SID(capability_bytes())
    changed = 0
    for path, kind, permission in _objects():
        with _open(path, kind) as handle:
            descriptor = security.GetSecurityInfo(handle, security.SE_KERNEL_OBJECT, security.DACL_SECURITY_INFORMATION)
            acl = descriptor.GetSecurityDescriptorDacl()
            if acl is None:
                raise RuntimeError("An isolation object has no access control list")
            owned = [index for index in range(acl.GetAceCount())
                     if acl.GetAce(index) == ((security.ACCESS_ALLOWED_ACE_TYPE, 0), permission, sid)]
            if (owned and not remove) or (not owned and remove):
                continue
            if remove:
                for index in reversed(owned):
                    acl.DeleteAce(index)
            else:
                acl.AddAccessAllowedAceEx(security.ACL_REVISION, 0, permission, sid)
            security.SetSecurityInfo(handle, security.SE_KERNEL_OBJECT, security.DACL_SECURITY_INFORMATION,
                                     None, None, acl, None)
            changed += 1
    return changed
