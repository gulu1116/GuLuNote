"""Explicit frozen roles; resource limits are applied before child execution."""

import os
from pathlib import Path
import subprocess
import sys

MODULES = {
    "supervisor": "app.supervisor.main",
    "worker": "app.worker.main",
    "thumbnail": "app.modules.assets.thumbnail",
    "pdf-extract": "app.modules.ai.pdf_extract",
    "backup": "app.supervisor.backup",
    "codex-bridge": "app.codex_bridge.server",
    "isolation-host": "app.desktop.isolation_host",
}


def resource_root():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))


def runtime_command(role, *args):
    if role not in {*MODULES, "api-admin", "api-lan", "migrate", "alembic"}:
        raise ValueError("Unknown runtime role")
    if getattr(sys, "frozen", False):
        binary = Path(sys.executable).with_name("GuLuNote.Cli.exe")
        return [str(binary), "_run", role, *map(str, args)]
    return [sys.executable, "-m", "app.desktop.roles", role, *map(str, args)]


def posix_limits(memory_bytes=512 * 1024**2, cpu_seconds=20):
    if os.name != "nt":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))


def limited_run(command, *, timeout, memory_bytes=512 * 1024**2, cpu_seconds=20, **kwargs):
    if os.name != "nt":
        return subprocess.run(command, timeout=timeout, **kwargs)
    import ctypes
    import win32api
    import win32job

    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"].update(
        LimitFlags=win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | win32job.JOB_OBJECT_LIMIT_PROCESS_TIME
        | win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        PerProcessUserTimeLimit=cpu_seconds * 10_000_000,
    )
    info["ProcessMemoryLimit"] = memory_bytes
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    check = kwargs.pop("check", False)
    process = None
    try:
        process = subprocess.Popen(command, creationflags=0x4 | 0x08000000, **kwargs)
        win32job.AssignProcessToJobObject(job, int(process._handle))
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [ctypes.c_void_p]
        if resume(int(process._handle)) != 0:
            raise OSError("Cannot resume restricted child")
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            win32job.TerminateJobObject(job, 1)
            process.wait()
            raise
        result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        if check:
            result.check_returncode()
        return result
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        win32api.CloseHandle(job)


class ProcessTree:
    """Close-on-owner-death Windows job; suspend children until they are owned."""

    def __init__(self):
        self.job = None
        if os.name == "nt":
            import win32job

            self.job = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)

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
                raise OSError("Cannot resume owned child")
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
