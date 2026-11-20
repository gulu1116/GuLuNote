import json
import zipfile

from app.desktop.config import DesktopConfig
from app.desktop.diagnostics import export
from app.infrastructure.runtime_gate import atomic_json


def test_diagnostic_export_does_not_include_notes_secrets_or_raw_error_details(tmp_path):
    config = DesktopConfig(tmp_path / "private-user", tmp_path / "bundle")
    (config.root / "secrets/account.txt").write_text("SECRET_ACCOUNT_CANARY", encoding="utf-8")
    (config.library / "note.txt").write_text("PRIVATE_NOTE_CANARY", encoding="utf-8")
    atomic_json(config.root / "runtime/desktop-status.json", {"state": "failed", "error": {"message": "RAW_ERROR_SECRET_CANARY"}})
    config.values["password"] = "CONFIG_SECRET_CANARY"
    target = tmp_path / "diagnostics.zip"
    export(config, target)
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["diagnostics.json"]
        content = archive.read("diagnostics.json")
        report = json.loads(content)
    assert report["has_error"] and report["state"] == "failed"
    assert b"CANARY" not in content and b"private-user" not in content
