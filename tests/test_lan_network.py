import importlib.util
from pathlib import Path
import json
import time
import pytest
from app.platform.lan import network_status

spec = importlib.util.spec_from_file_location("lan_network", Path(__file__).resolve().parents[1] / "deploy/lan_network.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_host_rules_reject_nonlocal_targets_and_shell_arguments():
    target = {"address": "192.168.2.3", "network": "192.168.2.0/24", "interface": "eth0"}
    assert module.validate_targets([target]) == [target]
    for patch in ({"address": "8.8.8.8"}, {"network": "0.0.0.0/0"}, {"interface": "lo"},
                  {"interface": "eth0;reboot"}, {"address": "127.0.0.1"}, {"network": "192.168.3.0/24"}):
        with pytest.raises(ValueError):
            module.validate_targets([{**target, **patch}])
    with pytest.raises(ValueError):
        module.Rules([target], 22, "test", binaries=["iptables"])
    with pytest.raises(ValueError):
        module.Rules([target], 8000, "bad;command", binaries=["iptables"])


def test_normalized_iptables_rules_are_recognized_without_removing_live_permissions():
    expected = ["PREROUTING", "-i", "eth0", "-s", "192.168.2.0/24", "-d", "192.168.2.3", "-p", "tcp", "--dport", "8000", "-m", "comment", "--comment", "GuLuNote-LAN-test", "-j", "RETURN"]
    printed = ["PREROUTING", "-s", "192.168.2.0/24", "-d", "192.168.2.3/32", "-i", "eth0", "-p", "tcp", "-m", "tcp", "--dport", "8000", "-m", "comment", "--comment", "GuLuNote-LAN-test", "-j", "RETURN"]
    assert module.Rules.same_rule(expected, printed)
    changed = printed.copy()
    changed[changed.index("8000")] = "8001"
    assert not module.Rules.same_rule(expected, changed)


def test_network_status_reports_missing_stale_failed_and_ready(tmp_path, monkeypatch):
    p = tmp_path / "status.json"
    monkeypatch.setenv("GULUNOTE_LAN_NETWORK_STATUS", str(p))
    assert network_status()["state"] == "waiting"
    p.write_text(json.dumps({"state": "ready", "checked_at": time.time() - 60}))
    assert network_status()["state"] == "waiting"
    p.write_text(json.dumps({"state": "failed", "checked_at": time.time(), "message": "permission denied"}))
    assert network_status() == {"state": "failed", "message": "permission denied"}
    p.write_text(json.dumps({"state": "ready", "checked_at": time.time()}))
    assert network_status()["state"] == "ready"
