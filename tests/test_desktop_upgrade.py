"""Startup confirmation and rollback must preserve the old knowledge base."""

import json
import pytest

from app.desktop.config import DesktopConfig
from app.desktop.upgrade import confirm, recover, rollback
from app.infrastructure.runtime_gate import atomic_json
from app.supervisor.inventory import HEAD, OLD, RECOVERY, SAFETY


def switched(tmp_path):
    config = DesktopConfig(tmp_path / "desktop", tmp_path / "bundle")
    config.values.update(active_version="2.0.0", previous_version="1.0.0")
    config.save()
    old = {"db_schema": "gulunote", "asset_root": "attachments"}
    new = {"db_schema": "gulunote_restore_1234", "asset_root": "stores/new/attachments"}
    atomic_json(config.library / "runtime/active.json", new)
    atomic_json(
        config.root / "runtime/upgrade-journal.json",
        dict(
            phase="switched",
            old_version="1.0.0",
            new_version="2.0.0",
            old_active=old,
            new_active=new,
        ),
    )
    return config, old, new


@pytest.mark.parametrize("revision", [OLD, SAFETY, RECOVERY, HEAD])
def test_startup_checks_only_identity_before_the_schema_decision(offline_copy, revision, monkeypatch):
    from types import SimpleNamespace

    from app import __version__
    from app.core.errors import Problem
    from app.core.types import uid
    from app.desktop import upgrade
    from app.supervisor.cutover import current

    with offline_copy(revision) as (db, _, before):
        config = SimpleNamespace(library=db.config.root, bundle=db.config.root / "bundle",
                                 values={"active_version": __version__})
        monkeypatch.setattr(upgrade, "connection_config", lambda cfg: db.config)
        if revision == RECOVERY:
            with pytest.raises(Problem, match="Unsupported schema"):
                upgrade.needs_upgrade(config, __version__)
        else:
            assert upgrade.needs_upgrade(config, __version__) is (revision != HEAD)
        assert not db.gate.read_active() and current(db) == before
        atomic_json(db.gate.active, {"epoch": uid()})
        with pytest.raises(Problem, match="Active library identity changed") as error:
            upgrade.needs_upgrade(config, __version__)
        assert error.value.status == 423


def test_unconfirmed_startup_preserves_both_stores_and_holds_writes(tmp_path):
    config, old, new = switched(tmp_path)
    candidate = config.library / new["asset_root"] / "preserved.txt"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("candidate remains available", encoding="utf-8")
    for command in (recover, recover, confirm, rollback):
        with pytest.raises(RuntimeError, match="未确认"):
            command(config)
    assert json.loads((config.library / "runtime/active.json").read_text()) == new
    assert config.values["active_version"] == "2.0.0"
    assert candidate.read_text() == "candidate remains available"


def test_released_startup_requires_matching_suite_and_preservation_for_rollback(tmp_path):
    from app.core.errors import Problem

    config, old, new = switched(tmp_path)
    new.update(cutover="test", version="2.0.0")
    atomic_json(config.library / "runtime/active.json", new)
    atomic_json(config.root / "runtime/upgrade-journal.json", {"phase": "completed"})
    path = config.library / "runtime/restore-journal.json"
    for phase in ("switching", "verified"):
        atomic_json(path, dict(id="test", phase=phase, old=old, new=new))
        with pytest.raises(Problem):
            confirm(config)
    atomic_json(path, dict(id="test", phase="released", old=old, new=new))
    with pytest.raises(RuntimeError, match="程序版本"):
        confirm(config, version="1.0.0")
    confirm(config)
    recover(config)
    assert json.loads((config.library / "runtime/active.json").read_text()) == new
    assert config.values["active_version"] == "2.0.0"
    with pytest.raises(RuntimeError, match="保全"):
        rollback(config)
    assert config.values["active_version"] == "2.0.0"
    assert json.loads((config.library / "runtime/active.json").read_text()) == new


def test_desktop_upgrade_only_previews_and_rejects_unbound_replace(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.desktop.lifecycle import Lifecycle

    config = DesktopConfig(tmp_path / "desktop", tmp_path / "bundle" / "2.0.0" / "payload")
    config.values.update(active_version="1.0.0")
    config.save()
    previous = config.bundle.parent.parent / "1.0.0" / "GuLuNote.Cli.exe"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b"synthetic")
    atomic_json(config.bundle / "payload-manifest.json", {"version": "2.0.0"})
    child = Mock(return_value=json.dumps({"preview_id": "test"}))
    owner = SimpleNamespace(config=config, child_command=child)
    with pytest.raises(RuntimeError, match="离线确认"):
        Lifecycle.check_upgrade(owner)
    child.assert_called_once_with("backup", "upgrade", timeout=600)
    assert config.values["active_version"] == "1.0.0"
    assert not (config.library / "runtime/active.json").exists()
    with pytest.raises(RuntimeError, match="替换开关"):
        Lifecycle.maintenance(owner, "restore", tmp_path / "sample.zip", True)
    assert child.call_count == 1
