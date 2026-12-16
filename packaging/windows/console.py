import json
from pathlib import Path
import re


def bind_build(bundle):
    # 所有冻结角色在导入业务模块前采用同一个安装版本。
    import app

    manifest = json.loads((bundle / "payload-manifest.json").read_text(encoding="utf-8"))
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", manifest["version"]):
        raise ValueError("安装版本无效")
    app.__version__ = manifest["version"]
    from app.supervisor.inventory import HEAD

    if manifest["schema_revision"] != HEAD:
        raise ValueError("安装清单与迁移版本不一致")


if __name__ == "__main__":
    import multiprocessing
    import sys

    multiprocessing.freeze_support()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if getattr(sys, "frozen", False):
        bind_build(Path(sys._MEIPASS))
    from app.desktop.entry import main

    main()
