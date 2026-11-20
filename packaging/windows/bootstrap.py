"""Stable, small launcher. Versioned application files stay available for rollback."""

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(sys.executable).resolve().parent
    installed = json.loads((root / "installed.json").read_text(encoding="utf-8-sig"))
    version = installed["version"]
    args = sys.argv[1:]
    if "--previous" in args:
        current = root / "versions" / version / "GuLuNote.Cli.exe"
        subprocess.run([str(current), "rollback", "--json"], check=True, cwd=current.parent)
        data = Path(os.getenv("GULUNOTE_DESKTOP_ROOT", str(Path(os.environ["LOCALAPPDATA"]) / "GuLuNote")))
        config = data / "config/runtime.json"
        values = json.loads(config.read_text(encoding="utf-8"))
        version = values.get("previous_version") or values.get("active_version")
        args.remove("--previous")
    if not version or any(c not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-" for c in version):
        raise ValueError("Invalid installed version")
    console = Path(sys.executable).stem == "GuLuNote.Cli"
    name = "GuLuNote.Cli.exe" if console else "GuLuNote.App.exe"
    binary = root / "versions" / version / name
    if not binary.is_file():
        raise FileNotFoundError("应用文件缺失，请使用安装包修复")
    return subprocess.call([str(binary), *args], cwd=binary.parent)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, str(exc), "GuLuNote", 0x10)
        raise SystemExit(1)
