#!/usr/bin/env python3
"""Start Compose with automatically discovered host LAN addresses (no certificates)."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gulunote_lan", ROOT / "backend/app/platform/lan.py")
lan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lan)


def main():
    addresses = lan.addresses()
    directory = ROOT / "build/deploy"
    directory.mkdir(parents=True, exist_ok=True)
    override = directory / "lan.generated.json"
    override.write_text(
        json.dumps(
            {
                "services": {
                    "app": {
                        "environment": {"GULUNOTE_LAN_ADDRESSES": ",".join(addresses)},
                        "ports": [f"{host}:8000:8000" for host in addresses],
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    args = sys.argv[1:] or ["up", "-d"]
    command = [
        "docker",
        "compose",
        "--env-file",
        str(ROOT / ".env"),
        "-f",
        str(ROOT / "deploy/compose.yaml"),
        "-f",
        str(override),
        *args,
    ]
    return subprocess.call(command, cwd=ROOT, env=os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
