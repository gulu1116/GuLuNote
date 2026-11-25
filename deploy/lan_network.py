"""Own only GuLuNote's LAN-port rules; never edit another program's chains."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import time
import urllib.request

PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))


def validate_targets(values):
    result = []
    for value in values:
        address = ipaddress.ip_address(value["address"])
        network = ipaddress.ip_network(value["network"])
        interface = value["interface"]
        if (address.version != 4 or address not in network
                or not any(network.subnet_of(n) for n in PRIVATE)
                or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,15}", interface)
                or interface == "lo"):
            raise ValueError("LAN targets must be local IPv4 subnets and explicit interfaces")
        result.append({"address": str(address), "network": str(network), "interface": interface})
    return result


def desired_rules(targets, port):
    rules = []
    for t in targets:
        peer = ["-i", t["interface"], "-s", t["network"]]
        destination = ["-d", t["address"], "-p", "tcp", "--dport", str(port)]
        for table, chain, args in [
            ("mangle", "PREROUTING", peer + destination),
            ("mangle", "OUTPUT", destination),
            ("filter", "INPUT", peer + destination),
            ("filter", "OUTPUT", destination),
            # Published Docker ports have already undergone destination NAT at FORWARD.
            ("filter", "FORWARD", peer + ["-p", "tcp", "-m", "conntrack", "--ctorigdst", t["address"], "--ctorigdstport", str(port), "--ctdir", "ORIGINAL"]),
            ("filter", "FORWARD", ["-o", t["interface"], "-d", t["network"], "-p", "tcp", "-m", "conntrack", "--ctorigdst", t["address"], "--ctorigdstport", str(port), "--ctdir", "REPLY"]),
        ]:
            rules.append((table, chain, args, "RETURN" if table == "mangle" else "ACCEPT"))
    return rules


class Rules:
    def __init__(self, targets, port, owner, run=subprocess.run, binaries=None):
        if not 1024 <= port <= 65535 or not re.fullmatch(r"[a-zA-Z0-9-]{1,40}", owner):
            raise ValueError("Invalid application port or rule owner")
        self.targets = validate_targets(targets)
        self.port, self.marker, self.run = port, "GuLuNote-LAN-" + owner, run
        self.binaries = binaries or [p for n in ("iptables-legacy", "iptables-nft") if (p := shutil.which(n))]
        if not self.binaries:
            raise RuntimeError("系统未提供局域网规则工具")

    def call(self, binary, table, *args):
        return self.run([binary, "-w", "3", "-t", table, *args], capture_output=True, text=True, timeout=8)

    def owned(self, binary, table):
        listing = self.call(binary, table, "-S")
        if listing.returncode:
            raise RuntimeError("无法读取系统网络规则，请检查部署的网络权限")
        found = []
        for line in listing.stdout.splitlines():
            parts = shlex.split(line)
            if parts[:1] != ["-A"] or "--comment" not in parts:
                continue
            if parts[parts.index("--comment") + 1] == self.marker:
                found.append(parts[1:])
        return found

    def reconcile(self, enabled):
        desired = desired_rules(self.targets, self.port) if enabled else []
        for binary in self.binaries:
            for table in ("mangle", "filter"):
                old = self.owned(binary, table)
                wanted = []
                for tab, chain, args, target in desired:
                    if tab != table:
                        continue
                    full = [chain, *args, "-m", "comment", "--comment", self.marker, "-j", target]
                    wanted.append(full)
                    if any(self.same_rule(rule, full) for rule in old):
                        continue
                    check = self.call(binary, table, "-C", *full)
                    if check.returncode == 1:
                        added = self.call(binary, table, "-I", chain, "1", *full[1:])
                        if added.returncode:
                            raise RuntimeError("未能准备本应用的局域网端口，请检查系统网络权限")
                    elif check.returncode:
                        raise RuntimeError("无法检查本应用的局域网规则")
                # Exact matching through -C accounts for iptables' normalized addresses.
                for rule in old:
                    if enabled and any(self.same_rule(rule, item) for item in wanted):
                        continue
                    removed = self.call(binary, table, "-D", *rule)
                    if removed.returncode not in (0, 1):
                        raise RuntimeError("未能撤销本应用的局域网规则")

    @staticmethod
    def same_rule(left, right):
        def canonical(parts):
            if not parts or len(parts) % 2 != 1:
                return tuple(parts)
            pairs = []
            for option, value in zip(parts[1::2], parts[2::2]):
                if (option, value) == ("-m", "tcp"):
                    continue
                if option in ("-s", "-d", "--ctorigdst"):
                    value = str(ipaddress.ip_network(value, strict=False))
                pairs.append((option, value))
            return parts[0], tuple(sorted(pairs))
        return canonical(left) == canonical(right)


def publish(path, state, message=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"state": state, "message": message, "checked_at": time.time()}), encoding="utf-8")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--local-port", type=int, default=8000)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--status", type=Path, default=Path("/status/status.json"))
    args = parser.parse_args()
    if not 1024 <= args.local_port <= 65535:
        parser.error("Invalid local application port")
    rules = Rules(json.loads(args.targets), args.port, args.owner)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while running:
            try:
                try:
                    with client.open(f"http://127.0.0.1:{args.local_port}/api/v1/runtime/access", timeout=2) as response:
                        state = json.loads(response.read(16384))["data"]["state"]
                    enabled = state in {"starting", "running"}
                except (OSError, ValueError, KeyError):
                    enabled = False
                rules.reconcile(enabled)
                publish(args.status, "ready" if enabled else "disabled")
            except (OSError, RuntimeError, subprocess.SubprocessError):
                publish(args.status, "failed", "系统未能准备局域网端口，请在部署电脑检查网络权限或安全软件的应用规则。")
            time.sleep(1)
    finally:
        rules.reconcile(False)
        publish(args.status, "disabled")


if __name__ == "__main__":
    main()
