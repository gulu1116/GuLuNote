from fastapi.testclient import TestClient
from app.main import create_app
from app.platform.lan import private_address, addresses, access_status
from test_notes import post
from app.infrastructure.runtime_gate import atomic_json
from app.core.types import uid


def test_lan_is_same_origin_and_never_management(db, monkeypatch):
    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", "10.42.0.2,127.0.0.1,8.8.8.8")
    monkeypatch.setenv("GULUNOTE_LAN_PUBLIC_PORT", "8000")
    atomic_json(db.config.root / "runtime/lan-status.json", {"state": "running", "opening": uid()})
    with TestClient(create_app(db.config, lan=True), base_url="http://10.42.0.2:8000") as c:
        boot = c.get("/api/v1/bootstrap").json()["data"]
        assert boot["capabilities"]["management"] is False
        c.epoch = boot["library_epoch"]
        c.headers["x-csrf-token"] = boot["csrf_token"]
        c.headers["Origin"] = "http://10.42.0.2:8000"
        assert post(c, "/notes", title="LAN", markdown="plain HTTP works").status_code == 200
        assert post(c, "/runtime/lan", action="disable").status_code == 403
        assert (
            post(
                c, "/providers", display_name="forbidden", kind="mock", endpoint="", model="mock"
            ).status_code
            == 403
        )
        assert (
            c.get(
                "/api/v1/bootstrap",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:8000",
                    "X-Forwarded-For": "127.0.0.1",
                    "X-Forwarded-Host": "localhost",
                },
            ).status_code
            == 403
        )
        assert c.get("/api/v1/bootstrap", headers={"Host": "evil.example"}).status_code == 403
        assert post(c, "/notes", title="CSRF").status_code == 200
        c.headers["Origin"] = "http://10.42.0.3:8000"
        assert post(c, "/notes", title="wrong origin").status_code == 403
        c.headers["Origin"] = "http://10.42.0.2:8000"
        c.headers["sec-fetch-site"] = "cross-site"
        assert post(c, "/notes", title="cross site").status_code == 403
    assert addresses() == ["10.42.0.2"]
    assert access_status(db.config.root)["urls"] == ["http://10.42.0.2:8000"]


def test_only_local_network_addresses_are_lan_targets():
    for host in ("10.1.2.3", "192.168.1.20", "172.16.1.2", "169.254.1.2"):
        assert private_address(host)
    for host in ("127.0.0.1", "localhost", "example.com", "8.8.8.8", "0.0.0.0", "100.64.0.1", None):
        assert not private_address(host)


def test_repeated_enable_keeps_active_connections(tmp_path):
    from unittest.mock import Mock
    from app.supervisor.lan import LANListeners
    manager = LANListeners(tmp_path)
    child = Mock()
    child.poll.return_value = None
    manager.processes = [child]
    manager.state = "running"
    manager.command({"action": "enable", "operation_id": "repeat"})
    child.terminate.assert_not_called()
    assert manager.state == "running"
    manager.command({"action": "disable", "operation_id": "close"})
    child.terminate.assert_called_once()
    assert manager.state == "disabled"


def test_windows_authorization_denied_never_opens_lan(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import app.supervisor.lan as lan
    import app.desktop.config as config
    import app.desktop.lan as desktop
    manager = lan.LANListeners(tmp_path)
    monkeypatch.setattr(lan, "os", SimpleNamespace(name="nt", getenv=lambda *_: "desktop"))
    monkeypatch.setattr(lan, "addresses", lambda: ["192.168.1.20"])
    monkeypatch.setattr(config, "DesktopConfig", lambda: object())
    monkeypatch.setattr(desktop, "firewall", Mock(side_effect=PermissionError("denied")))
    spawn = Mock()
    monkeypatch.setattr(lan.subprocess, "Popen", spawn)
    manager.command({"action": "enable", "operation_id": "enable"})
    spawn.assert_not_called()
    assert manager.state == "failed"
    assert "系统授权" in manager.status.read_text()


def test_local_status_and_lan_request_are_distinct_from_activation(client, db, monkeypatch):
    import json

    monkeypatch.setenv("GULUNOTE_LAN_ADDRESSES", "192.168.10.10")
    monkeypatch.setenv("GULUNOTE_LAN_PUBLIC_PORT", "8808")
    assert client.get("/api/v1/health/live").json()["data"]["live"]
    assert client.get("/api/v1/runtime/status").json()["data"]["api"] == "running"
    before = client.get("/api/v1/runtime/access").json()["data"]
    assert before["urls"] == ["http://192.168.10.10:8808"]
    command = db.config.root / "runtime/lan-command.json"
    try:
        for action in ("enable", "disable"):
            result = post(client, "/runtime/lan", action=action).json()["data"]
            assert result["state"] == "requested"
            assert json.loads(command.read_text(encoding="utf-8")) == {
                "action": action, "operation_id": result["operation_id"],
            }
            assert client.get("/api/v1/runtime/access").json()["data"]["state"] == before["state"]
    finally:
        command.unlink(missing_ok=True)
