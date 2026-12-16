"""Stable, small launcher. Versioned application files stay available for rollback."""

import ctypes
import json
import re
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(sys.executable).resolve().parent
    installed = json.loads((root / "installed.json").read_text(encoding="utf-8-sig"))
    version = installed["version"]
    args = sys.argv[1:]
    if "--previous" in args:
        raise ValueError("请退出服务并使用 GuLuNote.Cli.exe maintenance 预览并保全后回退")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", version):
        raise ValueError("Invalid installed version")
    console = Path(sys.executable).stem == "GuLuNote.Cli"
    name = "GuLuNote.Cli.exe" if console else "GuLuNote.App.exe"
    binary = root / "versions" / version / name
    if not binary.is_file():
        raise FileNotFoundError("应用文件缺失，请使用安装包修复")
    manifest = binary.parent / "_internal/payload-manifest.json"
    if json.loads(manifest.read_text(encoding="utf-8"))["version"] != version:
        raise ValueError("安装索引和程序版本不一致，请修复安装")
    return subprocess.call([str(binary), *args], cwd=binary.parent)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        if sys.stderr:
            print(str(exc), file=sys.stderr)
        else:
            ctypes.windll.user32.MessageBoxW(None, str(exc), "GuLuNote", 0x10)
        raise SystemExit(1)
