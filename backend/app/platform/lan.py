"""LAN address discovery shared by native runtime and Compose launcher."""

import ipaddress
import json
import os
import socket
import time
from pathlib import Path


def private_address(value):
    try:
        address = ipaddress.ip_address(value)
        return address.version == 4 and any(
            address in ipaddress.ip_network(net)
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
        )
    except (ValueError, TypeError):
        return False


def interfaces():
    """Physical Linux links for host deployment; no container or VPN addresses."""
    found = []
    if os.name == "nt" or not Path("/sys/class/net").exists():
        return found
    import fcntl
    import struct

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        for name in os.listdir("/sys/class/net"):
            if name.startswith(("lo", "docker", "br-", "veth", "tun", "tap", "virbr", "wg", "tailscale")):
                continue
            try:
                device = Path("/sys/class/net") / name
                if (device / "operstate").read_text().strip() in {"down", "lowerlayerdown", "notpresent"}:
                    continue
                packed = struct.pack("256s", name.encode()[:15])
                address = socket.inet_ntoa(fcntl.ioctl(probe.fileno(), 0x8915, packed)[20:24])
                mask = socket.inet_ntoa(fcntl.ioctl(probe.fileno(), 0x891b, packed)[20:24])
                if private_address(address):
                    kind = "wifi" if (device / "wireless").exists() else "ethernet" if (device / "device").exists() else "lan"
                    found.append({"address": address, "interface": name, "kind": kind,
                                  "network": str(ipaddress.ip_network(f"{address}/{mask}", strict=False))})
            except OSError:
                pass
    return found


def links():
    """Return private addresses with optional link hints, never adapter names or SSIDs."""
    configured = os.getenv("GULUNOTE_LAN_ADDRESSES")
    if configured is not None:
        wifi = os.getenv("GULUNOTE_LAN_WIFI", "").split(",")
        return {a: "wifi" if a in wifi else "lan" for a in map(str.strip, configured.split(","))
                if private_address(a)}
    if os.name != "nt" and Path("/sys/class/net").exists():
        return {row["address"]: row["kind"] for row in interfaces()}
    try:
        return {row[4][0]: "lan" for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                if private_address(row[4][0])}
    except OSError:
        return {}


def addresses():
    return sorted(links())


def network_status():
    path = os.getenv("GULUNOTE_LAN_NETWORK_STATUS")
    if not path:
        return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if time.time() - value["checked_at"] < 15:
            return {key: value.get(key, "") for key in ("state", "message")}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"state": "waiting", "message": "正在准备局域网连接，请稍候；若持续等待，请重新启动部署服务。"}


def public_port():
    return int(os.getenv("GULUNOTE_LAN_PUBLIC_PORT", os.getenv("GULUNOTE_PORT", "8000")))


def access_status(root):
    try:
        status = json.loads((root / "runtime/lan-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {"state": "disabled"}
    current = links()
    # A newly assigned IP must not be advertised before its worker is ready.
    hosts = current.keys() & status.pop("hosts", current)
    status["port"] = public_port()
    status["urls"] = [f"http://{host}:{status['port']}" for host in sorted(hosts)]
    status["links"] = {host: current[host] for host in hosts}
    if network := network_status():
        status["network"] = network
    return status
