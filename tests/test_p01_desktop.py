"""Windows 启动器替身与真实隔离配置。只对专属临时 test 根和可弃库调用。"""

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
from sqlalchemy.engine import make_url

from app import __version__
from app.core.errors import Problem
from app.desktop import entry, offline
from app.desktop.database import PrivateMySQL
from app.desktop.lifecycle import Lifecycle, request
from app.desktop.roles import migrate
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.supervisor.cutover import current, preview, read, release
from app.supervisor.inventory import HEAD, OLD, read_package


def test_stable_launcher_and_schema_guard(tmp_path):
    windows = Path("packaging/windows")
    bootstrap = runpy.run_path(str(windows / "bootstrap.py"))
    bind_build = runpy.run_path(str(windows / "console.py"))["bind_build"]
    cli = tmp_path / "GuLuNote.Cli.exe"
    target = tmp_path / "versions" / __version__ / cli.name
    manifest = target.parent / "_internal/payload-manifest.json"
    atomic_json(tmp_path / "installed.json", {"version": __version__})
    atomic_json(manifest, {"version": __version__, "schema_revision": HEAD})
    target.touch()
    bind_build(manifest.parent)
    with (patch.object(sys, "executable", str(cli)),
          patch.object(sys, "argv", [str(cli), "maintenance", "upgrade"]),
          patch("subprocess.call", return_value=0) as child):
        assert bootstrap["main"]() == 0
        child.assert_called_once_with([str(target), "maintenance", "upgrade"], cwd=target.parent)
        with patch.object(sys, "argv", [str(cli), "--previous"]), pytest.raises(ValueError):
            bootstrap["main"]()
        atomic_json(manifest, {"version": __version__, "schema_revision": OLD})
        with pytest.raises(ValueError):
            bind_build(manifest.parent)
        atomic_json(manifest, {"version": "9.9.9"})
        with pytest.raises(ValueError):
            bootstrap["main"]()
        assert child.call_count == 1
    assert 'Parameters: "maintenance"' in (windows / "installer.iss").read_text()
    assert 'collect_submodules("app")' in (windows / "gulunote.spec").read_text()


def test_frozen_public_entry(tmp_path):
    windows = Path("packaging/windows")
    cli = tmp_path / "GuLuNote.Cli.exe"
    bundle = tmp_path / "versions" / __version__ / "_internal"
    atomic_json(tmp_path / "installed.json", {"version": __version__})
    atomic_json(bundle / "payload-manifest.json", dict(version=__version__, schema_revision=HEAD))
    (bundle.parent / cli.name).touch()

    def launch(command, cwd):
        assert Path(command[0]) == bundle.parent / cli.name and cwd == bundle.parent
        with (patch.object(sys, "argv", command), patch.object(sys, "frozen", True, create=True),
              patch.object(sys, "_MEIPASS", str(bundle), create=True)):
            runpy.run_path(str(windows / "console.py"), run_name="__main__")
        return 0

    with (patch.object(sys, "executable", str(cli)),
          patch.object(sys, "argv", [str(cli), "maintenance", "records"]),
          patch("subprocess.call", launch), patch.object(offline, "execute", return_value={}) as action,
          redirect_stdout(StringIO())):
        assert runpy.run_path(str(windows / "bootstrap.py"))["main"]() == 0
    action.assert_called_once_with(action="records")


def test_private_server_bound_allocation(tmp_path):
    config = SimpleNamespace(root=tmp_path, bundle=tmp_path, library=tmp_path, values={})
    mysql = PrivateMySQL(config, None)
    mysql.data.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="新建"):
        mysql.start()
    with pytest.raises(RuntimeError, match="不能新建"):
        mysql.start(initialize_empty=True)
    mysql.connect = MagicMock()
    cursor = mysql.connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = ("owned", str(mysql.data))
    with pytest.raises(RuntimeError, match="不一致"):
        mysql.allocate("different")
    assert cursor.execute.call_count == 1
    names = {mysql.allocate("owned"), mysql.allocate("owned")}
    assert len(names) == 2
    statements = [c.args[0] for c in cursor.execute.call_args_list]
    assert sum(s.startswith("CREATE DATABASE") for s in statements) == 2
    assert sum(s.startswith("GRANT SELECT") for s in statements) == 2
    assert not any("IF NOT EXISTS" in s or "PRIVILEGES" in s or "%" in s for s in statements)


def invoke(*args):
    output = StringIO()
    with patch.object(sys, "argv", ["GuLuNote.Cli.exe", "maintenance", *args]), redirect_stdout(output):
        entry.main()
    return json.loads(output.getvalue())


def test_keyboard_reentry_after_failure():
    output = StringIO()
    with (patch("builtins.input", side_effect=["2", "5", "0"]),
          patch.object(offline, "execute", side_effect=[RuntimeError("held"), {"requests": []}]) as call,
          redirect_stdout(output)):
        offline.menu()
    assert "held" in output.getvalue() and "requests" in output.getvalue()
    assert call.call_count == 2


def exercise_desktop(db, schemas):
    root = db.config.root.parent / "desktop"
    assert "test" in root.parts and not root.exists()
    bundle = root / "versions" / __version__ / "_internal"
    atomic_json(bundle / "payload-manifest.json", dict(version=__version__, schema_revision=HEAD, files=[]))
    (root / "runtime").mkdir()
    old = "0.4.1"
    previous = bundle.parent.parent / old / "GuLuNote.Cli.exe"
    previous.parent.mkdir(exist_ok=True)
    previous.touch()
    config = SimpleNamespace(root=root, bundle=bundle, library=db.config.root,
                             values={"active_version": __version__}, save=Mock())
    owner = Lifecycle(config)
    children = []

    def child(*args, **kwargs):
        children.append(args)
        if args == ("backup", "upgrade"):
            return json.dumps(preview(db, "upgrade"))
        assert args == ("migrate",)
        migrate(cfg=db.config)

    owner.child_command = child

    def prepare(action, report, confirm=None):
        return invoke(action, "--preview-id", report["preview_id"], "--confirm",
                      confirm or report["confirmation"])

    with (patch.object(offline, "DesktopConfig", return_value=config),
          patch.object(PrivateMySQL, "start") as start,
          patch.object(PrivateMySQL, "stop") as stop,
          patch.object(PrivateMySQL, "allocate", side_effect=schemas) as allocate,
          patch.object(offline, "connection_config", return_value=db.config) as conn,
          patch("app.desktop.upgrade.connection_config", return_value=db.config),
          patch.object(Lifecycle, "spawn", side_effect=AssertionError) as spawn):
        with pytest.raises(SystemExit):
            invoke("initialize", "--confirm", "no")
        start.assert_not_called()
        with offline.offline_owner(root / "runtime", "upgrade"):
            with pytest.raises(SystemExit):
                invoke("upgrade")
            with pytest.raises(RuntimeError, match="离线维护"):
                request(config, "open")
            assert not list((root / "runtime").glob("request-*.json"))
        start.assert_not_called()
        with pytest.raises(RuntimeError, match="离线确认"):
            owner.check_upgrade()
        assert children == [("backup", "upgrade")]
        same = invoke("upgrade")
        assert same["schema"] == OLD and same["target_revision"] == HEAD
        assert same["target_program"] == __version__
        with pytest.raises(SystemExit, match="confirmation"):
            prepare("prepare", same, "wrong")
        allocate.assert_not_called()
        print("same version old schema needs offline upgrade; lock and wrong confirmation refused")
        config.values["active_version"] = old
        with pytest.raises(RuntimeError, match="离线确认"):
            owner.check_upgrade()
        original = current(db)
        report = invoke("upgrade")

        def interrupt(path, value):
            atomic_json(path, value)
            if path.parent.name == "candidate" and path.name.startswith("notes-"):
                raise RuntimeError("simulated loss")

        with (patch("app.supervisor.candidate.atomic_json", interrupt),
              pytest.raises(SystemExit, match="simulated loss")):
            prepare("prepare", report)
        assert db.gate.intent.exists() and not db.gate.read_active() and original == current(db)
        assert invoke("records")["maintenance-error"]["id"] == report["preview_id"]
        info = invoke("recover")
        item = next(r for r in info["requests"] if r["preview"] == report)
        assert item["can_resume"] and item["checkpoint"] and Path(item["protection"]).is_file()
        result = prepare("resume", report)
        assert result["phase"] == "verified" and result["new"]["version"] == __version__
        assert allocate.call_count == 2
        assert invoke("records")["restore-journal"]["phase"] == "verified"
        with pytest.raises(Problem):
            owner.check_upgrade()
        print("interrupted copy retained original; public recover/resume verified; no writes")

        def release_test(identity):
            active = Database(db.config)
            try:
                release(active, identity)
            finally:
                active.engine.dispose()

        release_test(result["id"])
        children.clear()
        for _ in range(2):
            owner.check_upgrade()
        assert config.values["active_version"] == __version__
        if old != __version__:
            assert config.values["previous_version"] == old
        assert children == [("migrate",), ("migrate",)]
        gate = db.gate
        released = read(gate.journal)
        atomic_json(gate.journal, {**released, "new": result["old"]})
        with pytest.raises(Problem):
            owner.check_upgrade()
        atomic_json(gate.journal, released)
        print(old, "->", __version__, "two startup checks no preview; ambiguous pointer held")
        source = Path(item["protection"])
        assert read_package(source)[0] == OLD
        mutable = root / "sample.zip"
        mutable.write_bytes(source.read_bytes())
        replaced = invoke("restore", "--input", str(mutable))
        mutable.write_bytes(b"changed")
        with pytest.raises(SystemExit):
            prepare("prepare", replaced)
        assert allocate.call_count == 2 and gate.read_active() == result["new"]
        restore = invoke("restore", "--input", str(source))
        result = prepare("prepare", restore)
        assert result["phase"] == "verified"
        release_test(result["id"])
        rollback = invoke("rollback")
        before = gate.read_active()
        saved = prepare("prepare", rollback)
        assert saved["phase"] == "preserved"
        found = next(r for r in invoke("records")["requests"] if r["phase"] == "preserved")
        assert found["trial_schema"] != found["candidate_schema"] == saved["new"]["db_schema"]
        for name in ("protection", "trial", "delta"):
            assert Path(found[name]).exists()
        with pytest.raises(SystemExit):
            prepare("confirm-rollback", rollback)
        assert gate.read_active() == before
        keys = ["8", rollback["preview_id"], found["preservation_confirmation"][-10:], "0"]
        with (patch("builtins.input", side_effect=keys), redirect_stdout(StringIO()),
              patch.object(sys, "argv", ["GuLuNote.Cli.exe", "maintenance"])):
            entry.main()
        result = read(gate.journal)
        assert result["id"] == rollback["preview_id"] and result["phase"] == "verified"
        assert result["new"] == gate.read_active() != before
        assert allocate.call_count == 6
        print("public restore, preserved rollback, records, wrong and fresh second confirmation OK")
        fresh = root / "empty"
        fresh.mkdir()
        config.library = fresh
        config.values = {}
        url = make_url(db.config.db_url).set(database=schemas[-1])
        assert "test" in fresh.parts and fresh.resolve() == fresh and not any(fresh.iterdir())
        assert db.config.mode == "test" and url.database.startswith("gulunote_test_")
        conn.return_value = replace(db.config, root=fresh, db_url=url.render_as_string(hide_password=False))
        initialized = invoke("initialize", "--confirm", "NEW")
        assert initialized["schema"] == HEAD and config.values["active_version"] == __version__
        start.assert_called_with(initialize_empty=True)
        spawn.assert_not_called()
        assert start.call_count == stop.call_count
        print("explicit new schema initialized; private start/stop paired; no business role")
    owner.processes.close()
