"""Explicit frozen roles; resource limits are applied before child execution."""

import os
from pathlib import Path
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MODULES = {
    "supervisor": "app.supervisor.main",
    "worker": "app.worker.main",
    "thumbnail": "app.modules.assets.thumbnail",
    "pdf-extract": "app.modules.ai.pdf_extract",
    "backup": "app.supervisor.backup",
    "codex-bridge": "app.codex_bridge.server",
    "isolation-host": "app.desktop.isolation_host",
}


def current_user_sid():
    """Return the current Windows process owner and close our token handle."""
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        win32api.CloseHandle(token)


def wait_for_exit(process, timeout):
    try:
        process.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        return False


def reap(process, timeout):
    if not wait_for_exit(process, timeout):
        process.kill()
        process.wait()


def resource_root():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))


def runtime_command(role, *args):
    if role not in MODULES and role not in {"api-admin", "api-lan", "migrate", "alembic"}:
        raise ValueError("Unknown runtime role")
    if getattr(sys, "frozen", False):
        binary = Path(sys.executable).with_name("GuLuNote.Cli.exe")
        return [str(binary), "_run", role, *map(str, args)]
    return [sys.executable, "-m", "app.desktop.roles", role, *map(str, args)]


_MEMORY_LIMIT = 512 * 1024**2


def posix_limits(*, cpu_seconds):
    if os.name != "nt":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_LIMIT,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))


def limited_run(command, *, timeout, **kwargs):
    if os.name != "nt":
        return subprocess.run(command, timeout=timeout, **kwargs)
    tree = ProcessTree(restricted=True)
    try:
        return tree.run(command, timeout=timeout, **kwargs)
    finally:
        tree.close()


class ProcessTree:
    """Close-on-owner-death Windows job; suspend children until they are owned."""

    def __init__(self, *, restricted=False):
        self.job = None
        self.restricted = restricted
        if os.name != "nt":
            return
        import win32job

        self.job = win32job.CreateJobObject(None, "")
        try:
            kind = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(self.job, kind)
            limits = info["BasicLimitInformation"]
            limits["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if restricted:
                limits["LimitFlags"] |= (
                    win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY | win32job.JOB_OBJECT_LIMIT_PROCESS_TIME
                )
                limits["PerProcessUserTimeLimit"] = 20 * 10_000_000
                info["ProcessMemoryLimit"] = _MEMORY_LIMIT
            win32job.SetInformationJobObject(self.job, kind, info)
        except BaseException:
            self.close()
            raise

    def popen(self, command, **kwargs):
        if self.job is None:
            return subprocess.Popen(command, **kwargs)
        import ctypes
        import win32job

        flags = kwargs.pop("creationflags", 0)
        process = subprocess.Popen(command, creationflags=flags | 0x4 | 0x08000000, **kwargs)
        try:
            win32job.AssignProcessToJobObject(self.job, int(process._handle))
            resume = ctypes.WinDLL("ntdll").NtResumeProcess
            resume.argtypes = [ctypes.c_void_p]
            if resume(int(process._handle)) != 0:
                role = "restricted" if self.restricted else "owned"
                raise OSError(f"Cannot resume {role} child")
            return process
        except BaseException:
            process.kill()
            process.wait()
            raise

    def run(self, command, *, timeout=None, check=False, capture_output=False, input=None, **kwargs):
        if capture_output:
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if input is not None:
            if "stdin" in kwargs:
                raise ValueError("stdin and input cannot be used together")
            kwargs["stdin"] = subprocess.PIPE
        with self.popen(command, **kwargs) as process:
            try:
                stdout, stderr = process.communicate(input=input, timeout=timeout)
            except BaseException:
                # A decoder owns a private job. A desktop command shares its job with siblings.
                if self.restricted and self.job is not None:
                    import win32job

                    try:
                        win32job.TerminateJobObject(self.job, 1)
                    except BaseException:
                        process.kill()
                        raise
                else:
                    process.kill()
                process.wait()
                raise
            result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            if check:
                result.check_returncode()
            return result

    def close(self):
        """Release the owner handle after graceful shutdown, killing leftovers."""
        if self.job is not None:
            import win32api

            win32api.CloseHandle(self.job)
            self.job = None
