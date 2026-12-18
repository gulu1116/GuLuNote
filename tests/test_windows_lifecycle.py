"""Management boundaries that can also be verified in the Linux test container."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.desktop.config import DesktopConfig
from app.desktop.lan import configure
from app.main import create_app


def test_desktop_config_keeps_origin_and_has_no_plaintext_credentials(tmp_path):
    first = DesktopConfig(tmp_path / "private", tmp_path / "bundle")
    original = first.url
    second = DesktopConfig(first.root, first.bundle)
    assert second.url == original
    assert "password" not in first.path.read_text()
    assert first.values["installation_id"] == second.values["installation_id"]
    if __import__("os").name != "nt":
        with pytest.raises(RuntimeError):
            first.credentials()


def test_desktop_action_is_local_csrf_protected_and_idempotent(db, tmp_path, monkeypatch):
    monkeypatch.setenv("GULUNOTE_DESKTOP_ROOT", str(tmp_path))
    for management in (True, False):
        with TestClient(create_app(db.config, management=management)) as client:
            boot = client.get("/api/v1/bootstrap").json()["data"]
            assert boot["capabilities"]["desktop_management"] is management
            data = {"operation_id": str(uuid4()), "library_epoch": boot["library_epoch"], "action": "open_backup"}
            assert client.post("/api/v1/runtime/desktop-action", json=data).status_code == 403
            client.headers["x-csrf-token"] = boot["csrf_token"]
            response = client.post("/api/v1/runtime/desktop-action", json=data)
            if management:
                assert response.status_code == 200
                assert client.post("/api/v1/runtime/desktop-action", json=data).headers["x-operation-replayed"] == "true"
                assert len(list(tmp_path.glob("runtime/request-*.json"))) == 1
                data.update(operation_id=str(uuid4()), action="arbitrary_command")
                assert client.post("/api/v1/runtime/desktop-action", json=data).status_code == 422
            else:
                assert response.status_code == 403 and response.json()["error"]["code"] == "LOCAL_ONLY"
                assert len(list(tmp_path.glob("runtime/request-*.json"))) == 1


def test_lan_certificate_validation_and_private_key_pair(tmp_path):
    config = DesktopConfig(tmp_path / "desktop", tmp_path / "bundle")
    info = configure(config, "192.168.1.123")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    certificate = x509.load_pem_x509_certificate(Path(info["certificate"]).read_bytes())
    assert certificate.fingerprint(hashes.SHA256()).hex() == info["fingerprint"]
    assert "server.key" not in info["certificate"]
    with pytest.raises(ValueError):
        configure(config, "bad/host")
    with pytest.raises(ValueError):
        configure(config, "192.168.1.124", config.values["tls_cert"], config.values["tls_key"])
    saved = json.loads(config.path.read_text())
    assert saved["lan_origins"] == ["https://192.168.1.123:8443"]


def test_desktop_status_does_not_report_running_after_owner_crash(tmp_path):
    from app.desktop.lifecycle import state

    config = DesktopConfig(tmp_path / "desktop", tmp_path / "bundle")
    status = config.root / "runtime/desktop-status.json"
    status.write_text(json.dumps({"state": "running", "pid": 12345}), encoding="utf-8")
    assert state(config)["state"] == "stopped"
    assert state(config)["unclean_shutdown"] is True


def test_bridge_environment_retains_os_roots_without_database_credentials(tmp_path):
    from types import SimpleNamespace
    from app.desktop.lifecycle import Lifecycle

    (tmp_path / "logs").mkdir()
    environments = []
    lifecycle = Lifecycle.__new__(Lifecycle)
    lifecycle.config = SimpleNamespace(root=tmp_path)
    lifecycle.logs = []
    lifecycle.env = {"SYSTEMROOT": r"C:\Windows", "SystemDrive": "C:",
                     "WINDIR": r"C:\Windows", "USERPROFILE": r"C:\Users\Example",
                     "GULUNOTE_CODEX_AUTH": "own-auth", "GULUNOTE_DB_URL": "synthetic-secret",
                     "UNRELATED_SECRET": "must-not-inherit"}
    lifecycle.processes = SimpleNamespace(popen=lambda *a, **kw: environments.append(kw["env"]))
    try:
        lifecycle.spawn("codex-bridge")
        assert environments == [{k: v for k, v in lifecycle.env.items()
                                 if k not in {"GULUNOTE_DB_URL", "UNRELATED_SECRET"}}]
    finally:
        for log in lifecycle.logs:
            log.close()


@pytest.mark.skipif(__import__("os").name != "nt", reason="Native Windows Tk event loop")
def test_window_waits_for_slow_startup_before_reading_stopped_state(tmp_path, monkeypatch):
    import sys
    import threading
    from types import SimpleNamespace
    from app.desktop import ui

    finished = threading.Event()
    release = threading.Event()
    original_tk = ui.tk.Tk

    def create_window():
        root = original_tk()
        root.withdraw()
        # Let the normal 500 ms status poll run while startup is still busy.
        root.after(1100, release.set)
        root.after(4000, root.destroy)
        return root

    class SlowStartup:
        running = False

        def __init__(self, config, notify):
            pass

        def run(self):
            release.wait(5)
            finished.set()

    monkeypatch.setattr(ui.tk, "Tk", create_window)
    monkeypatch.setattr(ui, "DesktopConfig", lambda: SimpleNamespace(
        root=tmp_path, bundle=tmp_path, url="http://127.0.0.1:8000"))
    monkeypatch.setattr(ui, "Lifecycle", SlowStartup)
    monkeypatch.setattr(ui, "state", lambda config: {"state": "stopped"})
    monkeypatch.setitem(sys.modules, "pystray", None)
    try:
        ui.main()
        assert finished.is_set(), "Window closed while its startup thread was still working"
    finally:
        release.set()
        assert finished.wait(5)
