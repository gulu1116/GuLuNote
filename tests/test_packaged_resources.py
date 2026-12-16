import hashlib
import json
from pathlib import Path
import runpy

import pytest

from app.desktop.config import DesktopConfig
from app.desktop.resources import verify


def test_installed_resource_corruption_and_unsafe_windows_paths_are_rejected(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    content = bundle / "resource.bin"
    content.write_bytes(b"complete component")
    record = {"path": "resource.bin", "size_bytes": content.stat().st_size, "sha256": hashlib.sha256(content.read_bytes()).hexdigest()}
    manifest = bundle / "payload-manifest.json"
    manifest.write_text(json.dumps({"version": "test", "files": [record]}))
    config = DesktopConfig(tmp_path / "data", bundle)
    verify(config)
    (config.root / "runtime/verified-payload.json").unlink()
    content.write_bytes(b"corrupt")
    with pytest.raises(RuntimeError):
        verify(config)
    for unsafe in ("../outside", "C:/Windows/file", r"..\outside"):
        manifest.write_text(json.dumps({"version": "test", "files": [{**record, "path": unsafe}]}))
        with pytest.raises(ValueError):
            verify(config)


def test_packaging_head_includes_annotated_alembic_revisions(tmp_path):
    repository = Path(__file__).resolve().parents[1]
    head = runpy.run_path(str(repository / "packaging/windows/payload.py"))["migration_head"]
    (tmp_path / "first.py").write_text('revision: str = "first"\ndown_revision: str | None = None\n')
    (tmp_path / "last.py").write_text('revision = "last"\ndown_revision = "first"\n')
    assert head(tmp_path) == "last"
    assert head(repository / "backend/migrations/versions") == "0017_library_safety"
