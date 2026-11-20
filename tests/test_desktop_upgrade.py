"""Startup confirmation and rollback must preserve the old knowledge base."""

import json

from app.desktop.config import DesktopConfig
from app.desktop.upgrade import confirm, recover, rollback
from app.infrastructure.runtime_gate import atomic_json


def switched(tmp_path):
    config = DesktopConfig(tmp_path / "desktop", tmp_path / "bundle")
    config.values.update(active_version="2.0.0", previous_version="1.0.0")
    config.save()
    old = {"db_schema": "gulunote", "asset_root": "attachments"}
    new = {"db_schema": "gulunote_restore_1234", "asset_root": "stores/new/attachments"}
    atomic_json(config.library / "runtime/active.json", new)
    atomic_json(config.root / "runtime/upgrade-journal.json", dict(
        phase="switched", old_version="1.0.0", new_version="2.0.0",
        old_active=old, new_active=new,
    ))
    return config, old, new


def test_unconfirmed_startup_restores_old_active_without_deleting_candidate(tmp_path):
    config, old, new = switched(tmp_path)
    candidate = config.library / new["asset_root"] / "preserved.txt"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("candidate remains available", encoding="utf-8")
    recover(config)
    assert json.loads((config.library / "runtime/active.json").read_text()) == old
    assert config.values["active_version"] == "1.0.0"
    assert candidate.read_text() == "candidate remains available"


def test_confirmed_startup_survives_recovery_and_explicit_rollback_uses_old_store(tmp_path):
    config, old, new = switched(tmp_path)
    confirm(config)
    recover(config)
    assert json.loads((config.library / "runtime/active.json").read_text()) == new
    assert config.values["active_version"] == "2.0.0"
    result = rollback(config)
    assert result["version"] == "1.0.0"
    assert json.loads((config.library / "runtime/active.json").read_text()) == old
