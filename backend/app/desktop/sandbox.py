"""Create the Codex child with a per-provider AppContainer token and stdio only.

This module is imported on Windows only. Failure is fatal for the Codex child;
there is deliberately no unrestricted-process fallback.
"""

import ctypes as C
from ctypes import wintypes as W
import hashlib
import io
import os
from pathlib import Path
import subprocess


class Startup(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR), ("title", W.LPWSTR),
        ("x", W.DWORD), ("y", W.DWORD), ("sx", W.DWORD), ("sy", W.DWORD),
        ("chars_x", W.DWORD), ("chars_y", W.DWORD), ("fill", W.DWORD), ("flags", W.DWORD),
        ("show", W.WORD), ("reserved_size", W.WORD), ("reserved_bytes", C.c_void_p),
        ("stdin", W.HANDLE), ("stdout", W.HANDLE), ("stderr", W.HANDLE),
    ]


class StartupEx(C.Structure):
    _fields_ = [("startup", Startup), ("attributes", C.c_void_p)]


class ProcessInfo(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


class SidAttributes(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("attributes", W.DWORD)]


class Capabilities(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("caps", C.POINTER(SidAttributes)), ("count", W.DWORD), ("reserved", W.DWORD)]


def _grant(path, sid, *, write=False, traverse=False):
    import ntsecuritycon as N
    import win32security as S

    path = Path(path)
    descriptor = S.GetNamedSecurityInfo(str(path), S.SE_FILE_OBJECT, S.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    permission = N.FILE_ALL_ACCESS if write else N.FILE_GENERIC_READ | N.FILE_GENERIC_EXECUTE
    if traverse:
        # Rust canonicalize/GetFinalPathNameByHandle queries directory metadata
        # along the path. This ACE never inherits to files or child directories.
        permission = N.FILE_GENERIC_READ | N.FILE_TRAVERSE
    acl.AddAccessAllowedAceEx(S.ACL_REVISION, 0 if traverse else 3, permission, sid)
    S.SetNamedSecurityInfo(str(path), S.SE_FILE_OBJECT, S.DACL_SECURITY_INFORMATION, None, None, acl, None)
    if write:
        label = S.ConvertStringSecurityDescriptorToSecurityDescriptor("S:(ML;OICI;NW;;;LW)", 1)
        S.SetNamedSecurityInfo(str(path), S.SE_FILE_OBJECT, S.LABEL_SECURITY_INFORMATION, None, None, None, label.GetSecurityDescriptorSacl())


class SandboxedProcess:
    def __init__(self, command, *, directory, work, env):
        import msvcrt
        import win32api
        import win32job
        import win32security as S

        kernel = C.WinDLL("kernel32", use_last_error=True)
        userenv = C.WinDLL("userenv", use_last_error=True)
        advapi = C.WinDLL("advapi32", use_last_error=True)
        create_profile = userenv.CreateAppContainerProfile
        create_profile.argtypes = [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p)]
        derive = userenv.DeriveAppContainerSidFromAppContainerName
        derive.argtypes = [W.LPCWSTR, C.POINTER(C.c_void_p)]
        name = "GuLuNote.Codex." + hashlib.sha256(str(Path(directory).resolve()).encode()).hexdigest()[:24]
        sid_pointer = C.c_void_p()
        result = create_profile(name, "GuLuNote Codex", "Isolated note assistant", None, 0, C.byref(sid_pointer))
        if result != 0 and derive(name, C.byref(sid_pointer)) != 0:
            raise OSError("Cannot create Codex AppContainer")
        advapi.GetLengthSid.argtypes = [C.c_void_p]
        length = advapi.GetLengthSid(sid_pointer)
        sid = S.SID(C.string_at(sid_pointer, length))
        # Grant directory metadata on ancestors, never inherited file access to
        # library/database/secrets. Only explicit Codex paths are writable.
        for target in {Path(directory), Path(work), Path(env["TEMP"])}:
            target.mkdir(parents=True, exist_ok=True)
            _grant(target, sid, write=True)
            parent = target.parent
            while parent != Path(os.environ["LOCALAPPDATA"]).parent and parent != parent.parent:
                _grant(parent, sid, traverse=True)
                parent = parent.parent
        # Installed program files are read-only for a standard user. The
        # installer grants AppContainers read/execute on the Codex binaries;
        # never try to rewrite Program Files ACLs during normal startup.
        internet_sid = S.ConvertStringSidToSid("S-1-15-3-1")  # internetClient capability
        internet_buffer = C.create_string_buffer(bytes(internet_sid))
        cap = SidAttributes(C.cast(internet_buffer, C.c_void_p), 4)
        capabilities = Capabilities(sid_pointer, C.pointer(cap), 1, 0)
        size = C.c_size_t()
        initialize = kernel.InitializeProcThreadAttributeList
        initialize.argtypes = [C.c_void_p, W.DWORD, W.DWORD, C.POINTER(C.c_size_t)]
        initialize(None, 2, 0, C.byref(size))
        attributes = C.create_string_buffer(size.value)
        if not initialize(attributes, 2, 0, C.byref(size)):
            raise C.WinError(C.get_last_error())
        update = kernel.UpdateProcThreadAttribute
        update.argtypes = [C.c_void_p, W.DWORD, C.c_size_t, C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p]
        parent_in, child_in = os.pipe()
        child_out, parent_out = os.pipe()
        stderr = os.open(os.devnull, os.O_WRONLY)
        inherited = [msvcrt.get_osfhandle(x) for x in (parent_in, parent_out, stderr)]
        for fd in (parent_in, parent_out, stderr):
            os.set_inheritable(fd, True)
        handle_list = (W.HANDLE * 3)(*inherited)
        self._handle = None
        self._job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
        info["JobMemoryLimit"] = 1024 * 1024**2
        win32job.SetInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation, info)
        try:
            for key, value in ((0x20009, capabilities), (0x20002, handle_list)):
                if not update(attributes, 0, key, C.byref(value), C.sizeof(value), None, None):
                    raise C.WinError(C.get_last_error())
            startup = StartupEx()
            startup.startup.cb = C.sizeof(startup)
            startup.startup.flags = 0x100
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = inherited
            startup.attributes = C.cast(attributes, C.c_void_p)
            pi = ProcessInfo()
            create = kernel.CreateProcessW
            create.argtypes = [W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL, W.DWORD, C.c_void_p, W.LPCWSTR, C.POINTER(StartupEx), C.POINTER(ProcessInfo)]
            environment = C.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0\0")
            if not create(str(command[0]), C.create_unicode_buffer(subprocess.list2cmdline(command)), None, None, True,
                          0x80000 | 0x400 | 0x08000000 | 0x4, environment, str(work), C.byref(startup), C.byref(pi)):
                raise C.WinError(C.get_last_error())
            self._handle = pi.process
            self.pid = pi.pid
            win32job.AssignProcessToJobObject(self._job, int(pi.process))
            resume = kernel.ResumeThread
            resume.argtypes = [W.HANDLE]
            if resume(pi.thread) == 0xFFFFFFFF:
                raise C.WinError(C.get_last_error())
            win32api.CloseHandle(int(pi.thread))
        except BaseException:
            if self._handle:
                win32job.TerminateJobObject(self._job, 1)
            os.close(child_in)
            os.close(child_out)
            win32api.CloseHandle(self._job)
            raise
        finally:
            for fd in (parent_in, parent_out, stderr):
                os.close(fd)
            kernel.DeleteProcThreadAttributeList.argtypes = [C.c_void_p]
            kernel.DeleteProcThreadAttributeList(attributes)
            advapi.FreeSid.argtypes = [C.c_void_p]
            advapi.FreeSid(sid_pointer)
        self.stdin = io.TextIOWrapper(os.fdopen(child_in, "wb", buffering=0), encoding="utf-8", write_through=True)
        self.stdout = io.TextIOWrapper(os.fdopen(child_out, "rb"), encoding="utf-8")

    def poll(self):
        import win32process

        result = win32process.GetExitCodeProcess(int(self._handle))
        return None if result == 259 else result

    def wait(self, timeout=None):
        import win32event

        result = win32event.WaitForSingleObject(int(self._handle), int(timeout * 1000) if timeout is not None else -1)
        if result == win32event.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("Codex", timeout)
        return self.poll()

    def terminate(self):
        import win32job

        win32job.TerminateJobObject(self._job, 1)

    kill = terminate

    def __del__(self):
        import win32api

        for handle in (getattr(self, "_handle", None), getattr(self, "_job", None)):
            if handle:
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
