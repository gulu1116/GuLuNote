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

    job = win32job.CreateJobObject(None, None)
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
