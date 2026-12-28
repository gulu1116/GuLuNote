#!/usr/bin/env python3
"""Start Compose with automatically discovered host LAN addresses (no certificates)."""

import importlib.util
import hashlib
import platform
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
    services = {"app": {
        "environment": {"GULUNOTE_LAN_ADDRESSES": ",".join(addresses)},
        "ports": [f"{host}:8000:8000" for host in addresses],
    }}
    override_data = {"services": services}
    if platform.system() == "Linux":
        targets = [row for row in lan.interfaces() if row["address"] in addresses]
        services["app"]["environment"]["GULUNOTE_LAN_WIFI"] = ",".join(
            row["address"] for row in targets if row["kind"] == "wifi"
        )
        services["app"]["environment"]["GULUNOTE_LAN_NETWORK_STATUS"] = "/data/runtime/lan-network/status.json"
        services["app"]["volumes"] = ["lan-network-state:/data/runtime/lan-network:ro"]
        override_data["volumes"] = {"lan-network-state": {}}
        services["lan-network"] = {
            "image": "gulunote-lan-network:0.8.8",
            "build": {"context": "..", "dockerfile": "deploy/LanNetwork.Dockerfile"},
            "network_mode": "host", "cap_drop": ["ALL"], "cap_add": ["NET_ADMIN", "NET_RAW"],
            "security_opt": ["no-new-privileges:true"], "read_only": True,
            "tmpfs": ["/run:size=1m"], "restart": "unless-stopped",
            "volumes": ["lan-network-state:/status"],
            "command": ["--targets", json.dumps(targets), "--owner", hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]],
        }
    override.write_text(json.dumps(override_data, indent=2), encoding="utf-8")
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
