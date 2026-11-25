"""Isolated network fault fixture; never run with the host network namespace."""
import http.server
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

assert os.getenv("GULUNOTE_ISOLATED_NETWORK_TEST") == "1"
root = Path("/status")
state = root / "desired-state"
state.write_text("disabled")

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": {"state": state.read_text().strip()}} if self.path == "/api/v1/runtime/access" else {"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_):
        pass

for port in (8000, 18041, 18042):
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
for args in (["-N", "OTHER-POLICY"], ["-A", "OTHER-POLICY", "-j", "DROP"],
             ["-A", "PREROUTING", "-i", "eth0", "-p", "tcp", "-m", "multiport", "--dports", "18041,18042", "-j", "OTHER-POLICY"]):
    subprocess.run(["iptables-legacy", "-t", "mangle", *args], check=True)
address = socket.gethostbyname(socket.gethostname())
network = str(ipaddress.ip_network(address + "/20", strict=False))
command = ["python", "/app/lan_network.py", "--targets", json.dumps([{"address": address, "network": network, "interface": "eth0"}]), "--port", "18041", "--owner", "isolated-test"]
child = subprocess.Popen(command)
(root / "fixture-ready").write_text(address)
try:
    while child.poll() is None:
        time.sleep(1)
finally:
    child.terminate()
    child.wait(timeout=15)
