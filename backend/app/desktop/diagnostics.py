"""Export an allowlisted status snapshot without notes, credentials or raw logs."""

import io
import json
import platform
from pathlib import Path
import zipfile

from app.platform.files import durable_write


def export(config, destination):
    from app.desktop.lifecycle import state

    status = state(config)
    report = {
        "format": "gulunote-diagnostics", "version": 1,
        "platform": platform.platform(), "python": platform.python_version(),
        "state": status.get("state"), "phase": status.get("phase"),
        "has_error": bool(status.get("error")),
        "ports": {key: config.values.get(key) for key in ("http_port", "mysql_port", "lan_port")},
        "components": {name: (config.bundle / name).is_file() for name in
                       ("front/dist/index.html", "mysql/bin/mysqld.exe", "codex/codex.exe")},
    }
    manifest = config.bundle / "payload-manifest.json"
    if manifest.exists():
        value = json.loads(manifest.read_text(encoding="utf-8"))
        report["package"] = {key: value.get(key) for key in ("version", "source_commit", "dirty", "schema_revision", "dependency_lock_sha256")}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("diagnostics.json", json.dumps(report, ensure_ascii=False, indent=2))
    destination = Path(destination).resolve()
    durable_write(destination, output.getvalue())
    return {"path": str(destination), "state": "completed"}
