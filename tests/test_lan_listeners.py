"""Exercise native and Compose LAN lifecycles without changing the machine's network."""
from unittest.mock import Mock

import pytest

from app.platform.lan import access_status
from app.supervisor import lan


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", "192.168.1.15")
    monkeypatch.setenv("GULUNOTE_LAN_PUBLIC_PORT", "18080")
    for key in ("GULUNOTE_LAN_BIND", "GULUNOTE_LAN_NETWORK_STATUS", "GULUNOTE_DESKTOP_ROOT"):
        monkeypatch.delenv(key, raising=False)
    workers = {}

    def spawn(*args, env, **kwargs):
        worker = Mock()
        worker.poll.return_value = None
        workers[env["GULUNOTE_LAN_BIND"]] = worker
        return worker

    monkeypatch.setattr(lan.subprocess, "Popen", spawn)
    monkeypatch.setattr(lan, "runtime_command", lambda role: [role])
    monkeypatch.setattr(lan, "ready", Mock(return_value=True))
    return workers


def enable(root):
    manager = lan.LANListeners(root)
    manager.command({"action": "enable", "operation_id": "open"})
    manager.tick()
    return manager


def refresh(manager, monkeypatch, *hosts):
    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", ",".join(hosts))
    manager.refresh_at = 0
    manager.tick()


def test_repeated_enable_keeps_active_connections(tmp_path, service):
    manager = enable(tmp_path)
    child = service["192.168.1.15"]
    before = access_status(tmp_path)
    manager.command({"action": "enable", "operation_id": "repeat"})
    child.terminate.assert_not_called()
    assert manager.state == "running"
    assert access_status(tmp_path) == before
    manager.command({"action": "disable", "operation_id": "close"})
    child.terminate.assert_called_once()
    assert manager.state == "disabled"
    manager.tick()
    assert not manager.listeners


def test_address_change_does_not_advertise_an_unbound_ip(tmp_path, service, monkeypatch):
    manager = enable(tmp_path)
    first = access_status(tmp_path)
    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", "192.168.1.27")
    assert access_status(tmp_path)["urls"] == []
    refresh(manager, monkeypatch, "192.168.1.27")
    service["192.168.1.15"].terminate.assert_called_once()
    status = access_status(tmp_path)
    assert status["opening"] != first["opening"]
    assert status["urls"] == ["http://192.168.1.27:18080"]
    assert lan.ready.call_args.args[::2] == ("192.168.1.27", "192.168.1.27")


def test_added_and_removed_adapter_preserve_other_sessions(tmp_path, service, monkeypatch):
    manager = enable(tmp_path)
    before = access_status(tmp_path)
    lan.ready.return_value = False
    monkeypatch.setenv("GULUNOTE_LAN_WIFI", "10.0.1.42")
    refresh(manager, monkeypatch, "192.168.1.15", "10.0.1.42")
    assert access_status(tmp_path) == before
    lan.ready.return_value = True
    manager.tick()
    both = access_status(tmp_path)
    assert both["opening"] == before["opening"]
    assert both["links"]["10.0.1.42"] == "wifi"
    assert both["urls"] == ["http://10.0.1.42:18080", *before["urls"]]
    refresh(manager, monkeypatch, "192.168.1.15")
    service["10.0.1.42"].terminate.assert_called_once()
    service["192.168.1.15"].terminate.assert_not_called()
    assert access_status(tmp_path) == before


def test_disconnect_reconnect_and_close_while_disconnected(tmp_path, service, monkeypatch):
    manager = enable(tmp_path)
    first = access_status(tmp_path)
    refresh(manager, monkeypatch)
    assert manager.state == "waiting" and not manager.listeners
    assert "opening" not in access_status(tmp_path)
    refresh(manager, monkeypatch, "192.168.1.15")
    assert access_status(tmp_path)["opening"] != first["opening"]
    refresh(manager, monkeypatch)
    manager.command({"action": "disable", "operation_id": "stop"})
    refresh(manager, monkeypatch, "192.168.1.15")
    assert manager.state == "disabled" and not manager.listeners


def test_failed_adapter_does_not_close_working_one(tmp_path, service, monkeypatch):
    manager = enable(tmp_path)
    refresh(manager, monkeypatch, "192.168.1.15", "10.0.1.42")
    service["10.0.1.42"].poll.return_value = 1
    manager.tick()
    status = access_status(tmp_path)
    assert status["state"] == "running"
    assert status["unavailable"] == ["10.0.1.42"]
    assert status["urls"] == ["http://192.168.1.15:18080"]
    service["192.168.1.15"].terminate.assert_not_called()
    service["192.168.1.15"].poll.return_value = 1
    manager.tick()
    assert manager.state == "failed" and not manager.listeners


def test_port_becoming_available_recovers_only_that_adapter(tmp_path, service, monkeypatch):
    manager = enable(tmp_path)
    before = access_status(tmp_path)
    first, second = "192.168.1.15", "10.0.1.42"
    original = service[first]
    refresh(manager, monkeypatch, first, second)
    failed = service[second]
    failed.poll.return_value = 1
    manager.tick()
    assert access_status(tmp_path)["unavailable"] == [second]

    # No repeated process launch while the conflict persists.
    available = Mock(return_value=False)
    monkeypatch.setattr(lan, "port_available", available)
    refresh(manager, monkeypatch, first, second)
    available.assert_not_called()
    manager.retry_at[second] = 0
    refresh(manager, monkeypatch, first, second)
    available.assert_called_once_with(second, 18080)
    assert service[second] is failed

    available.return_value = True
    lan.ready.return_value = False
    refresh(manager, monkeypatch, first, second)
    assert service[second] is not failed
    assert access_status(tmp_path)["urls"] == before["urls"]
    lan.ready.return_value = True
    manager.tick()
    recovered = access_status(tmp_path)
    assert recovered["urls"] == ["http://10.0.1.42:18080", *before["urls"]]
    assert not recovered["unavailable"]
    assert recovered["opening"] == before["opening"]
    assert service[first] is original
    original.terminate.assert_not_called()


def test_compose_uses_one_worker_and_waits_for_network(tmp_path, service, monkeypatch):
    monkeypatch.setenv("GULUNOTE_LAN_BIND", "0.0.0.0")
    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", "192.168.1.15,10.1.1.12")
    monkeypatch.setenv("GULUNOTE_LAN_PORT", "8000")
    network = {"state": "waiting", "message": ""}
    monkeypatch.setattr(lan, "network_status", lambda: network)
    manager = enable(tmp_path)
    assert list(service) == ["0.0.0.0"] and manager.state == "starting"
    network["state"] = "ready"
    manager.tick()
    lan.ready.assert_called_once_with("0.0.0.0", 8000, "10.1.1.12")
    assert access_status(tmp_path)["urls"] == ["http://10.1.1.12:18080", "http://192.168.1.15:18080"]
    manager.stop()
    service["0.0.0.0"].terminate.assert_called_once()


def test_health_checks_response_body_and_uses_requested_host(monkeypatch):
    connection = Mock()
    monkeypatch.setattr(lan.http.client, "HTTPConnection", connection)
    monkeypatch.setenv("GULUNOTE_LAN_PUBLIC_PORT", "18080")
    probe = connection.return_value
    response = probe.getresponse.return_value
    response.status = 200
    response.read.side_effect = [b"unrelated server", b'{"data":{"ready":false}}', b'{"data":{"ready":true}}']
    assert [lan.ready("192.168.1.15", 18080, "192.168.1.15") for _ in range(3)] == [False, False, True]
    assert probe.request.call_args.kwargs["headers"] == {"Host": "192.168.1.15:18080"}
    assert probe.close.call_count == 3
