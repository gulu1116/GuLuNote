"""LAN address discovery shared by native runtime and Compose launcher."""

import ipaddress
import json
import os
import socket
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


def addresses():
    configured = os.getenv("GULUNOTE_LAN_ADDRESSES")
    if configured is not None:
        return sorted({a.strip() for a in configured.split(",") if private_address(a.strip())})
    found = set()
    if os.name != "nt" and Path("/sys/class/net").exists():
        import fcntl
        import struct

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            for name in os.listdir("/sys/class/net"):
                # Virtual container / VPN addresses are not links other LAN devices use.
                if name.startswith(("lo", "docker", "br-", "veth", "tun", "tap", "virbr")):
                    continue
                try:
                    result = fcntl.ioctl(
                        probe.fileno(), 0x8915, struct.pack("256s", name.encode()[:15])
                    )
                    found.add(socket.inet_ntoa(result[20:24]))
                except OSError:
                    pass
    else:
        try:
            found.update(
                row[4][0] for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            )
        except OSError:
            pass
    return sorted(a for a in found if private_address(a))


def public_port():
    return int(os.getenv("GULUNOTE_LAN_PUBLIC_PORT", os.getenv("GULUNOTE_PORT", "8000")))


def access_status(root):
    try:
        status = json.loads((root / "runtime/lan-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {"state": "disabled"}
    status["urls"] = [f"http://{host}:{public_port()}" for host in addresses()]
    status["port"] = public_port()
    return status
