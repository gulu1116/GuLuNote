"""Linux launcher for a running manual service or an offline source checkout."""

import os
from pathlib import Path
import subprocess
import sys
import time

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from app.core.config import Config
from app.demo.session import execute, read
from app.platform.locks import try_exclusive


def systemctl(*args):
    return subprocess.check_output(["systemctl", "--user", *args], text=True).strip()


def identify(url):
    with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
        return client.get("/api/v1/bootstrap").raise_for_status().json()["data"]["library_id"]


def main(action):
    os.umask(0o077)
    if os.getenv("GULUNOTE_DB_URL") or os.getenv("GULUNOTE_DB_HOST"):
        if not os.getenv("GULUNOTE_DATA_ROOT"):
            raise SystemExit("离线导入需要设置应用的数据目录")
        cfg = Config.load()
        if not (cfg.root / "runtime").is_dir():
            raise SystemExit("未找到已初始化的应用目录")
        print(execute(cfg, cfg.origins[0], action))
        return
    pattern = os.getenv("GULUNOTE_DEMO_UNIT", "gulunote-manual-*.service")
    units = systemctl(
        "list-units", "--state=active", "--plain", "--no-legend", pattern
    ).splitlines()
    if len(units) != 1:
        raise SystemExit("请启动唯一的验收服务，或通过 GULUNOTE_DEMO_UNIT 指定服务名")
    unit = units[0].split()[0]
    info = dict(
        line.split("=", 1)
        for line in systemctl(
            "show", unit, "-p", "MainPID", "-p", "Transient", "-p", "WorkingDirectory"
        ).splitlines()
    )
    pid = info["MainPID"]
    proc = Path("/proc") / pid
    if b"app.supervisor.main" not in (proc / "cmdline").read_bytes().split(b"\0"):
        raise SystemExit("目标服务不是 GuLuNote")
    env = dict(
        x.split("=", 1)
        for x in (proc / "environ").read_text().split("\0")
        if x.startswith("GULUNOTE_")
    )
    os.environ.update(env)
    root = Path(env["GULUNOTE_DATA_ROOT"])
    cwd = Path(info["WorkingDirectory"])
    transient = info["Transient"] == "yes"
    if (root / "runtime/supervisor.pid").read_text().strip() != pid or (
        transient and not (cwd / "launch.sh").is_file()
    ):
        raise SystemExit("服务身份或启动文件不匹配")
    cfg = Config.load()
    url = f"http://127.0.0.1:{int(env['GULUNOTE_PORT'])}"
    lid = identify(url)
    legacy = Path.home() / ".local/share/gulunote-manual-seed" / unit
    work = legacy if (legacy / "before.json").exists() else root / "runtime/demo"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with try_exclusive(work / "lock") as owned:
        if not owned:
            raise SystemExit("已有演示操作正在运行")
        if (
            action == "start"
            and (work / "after.json").exists()
            and read(work / "after.json")["library"] == lid
        ):
            print("已导入，复用现有数据", url)
            return
        systemctl("stop", unit)
        try:
            print(execute(cfg, url, action, work, lid))
        finally:
            if transient:
                subprocess.run(
                    [
                        "systemd-run",
                        "--user",
                        "--unit=" + unit,
                        "-p",
                        "Restart=on-failure",
                        "-p",
                        "RestartSec=3s",
                        "-p",
                        f"WorkingDirectory={cwd}",
                        cwd / "launch.sh",
                    ],
                    check=True,
                )
            else:
                systemctl("start", unit)
            for _ in range(40):
                time.sleep(1)
                try:
                    if identify(url) == lid:
                        print("应用已就绪", url)
                        break
                except httpx.HTTPError:
                    continue
            else:
                raise RuntimeError("应用重启后未通过就绪检查")


if __name__ == "__main__":
    if sys.argv[1:] not in (["start"], ["clean"]):
        raise SystemExit("使用 start.sh 或 clean.sh")
    main(sys.argv[1])
