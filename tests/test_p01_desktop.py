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
from app.supervisor.cutover import current, preview, read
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


def historical_suite(db, name, version):
    """独立生成既有 0017 历史输入，不变更已验真套件或调用放写。"""
    from app.core.types import uid, digest, now
    from app.supervisor.candidate import build
    from app.supervisor.backup import publish_backup
    from app.modules.transfer.archive import sha

    assert db.config.mode == "test" and "test" in db.config.root.parts
    assert not db.gate.read_active() and not db.gate.journal.exists()
    snapshot = current(db)
    identity = uid()
    folder = db.config.root / "backups" / identity
    folder.mkdir()
    package = folder / "before.zip"
    publish_backup(snapshot, package)
    info = dict(cutover=identity, generation=uid(), db_schema=name, version=version, revision=HEAD,
                library_id=snapshot[1]["libraries"][0]["id"], epoch=uid())
    info["asset_root"] = "stores/" + info["generation"] + "/attachments"
    base, _ = build(db, read_package(package), info, folder, at=now())
    record = dict(id=identity, phase="released", baseline=digest(base), new=info,
                  protected=sha(package.read_bytes()))
    atomic_json(folder / "baseline.json", base)
    atomic_json(folder / "journal.json", record)
    atomic_json(db.gate.journal, record)
    atomic_json(db.gate.active, info)


def exercise_desktop(db, schemas, mode="upgrade"):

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
                             values={"active_version": __version__}, save=Mock(), environment=Mock(return_value={}))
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
          patch.object(offline, "connection_config", return_value=db.config),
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
        if mode == "rollback":
            historical_suite(db, schemas[-2], __version__)
            config.values["active_version"] = __version__
            report = invoke("rollback")
        elif mode == "restore":
            from app.supervisor.backup import publish_backup
            source = root / "sample.zip"
            publish_backup(current(db), source)
            replaced = invoke("restore", "--input", str(source))
            raw = source.read_bytes()
            source.write_bytes(b"changed")
            with pytest.raises(SystemExit):
                prepare("prepare", replaced)
            allocate.assert_not_called()
            source.write_bytes(raw)
            report = invoke("restore", "--input", str(source))
        else:
            report = invoke("upgrade")
        original = db.gate.read_active()

        def interrupt(path, value):
            atomic_json(path, value)
            if path.parent.name == "candidate" and path.name.startswith("notes-"):
                raise RuntimeError("simulated loss")

        with (patch("app.supervisor.candidate.atomic_json", interrupt),
              pytest.raises(SystemExit, match="simulated loss")):
            prepare("prepare", report)
        assert db.gate.intent.exists() and db.gate.read_active() == original
        assert invoke("records")["maintenance-error"]["id"] == report["preview_id"]
        info = invoke("recover")
        item = next(r for r in info["requests"] if r["preview"] == report)
        assert item["can_resume"] and item["checkpoint"] and Path(item["protection"]).is_file()
        result = prepare("resume", report)
        if mode == "rollback":
            assert result["phase"] == "preserved" and db.gate.read_active() == original
            with pytest.raises(SystemExit):
                prepare("confirm-rollback", report)
            result = prepare("confirm-rollback", report, result["preservation_confirmation"])
        assert result["phase"] == "verified" and result["new"]["version"] == __version__
        assert allocate.call_count == 2
        identity = result["id"]
        active = Database(db.config)
        before = current(active)
        with (patch("app.desktop.config.DesktopConfig", return_value=config),
              patch.object(Lifecycle, "status"), patch.object(sys, "argv", ["cli", "start", "--no-browser"])):
            for _ in range(2):
                with pytest.raises(Problem) as held:
                    entry.main()
                assert held.value.status == 423
        gate = active.gate
        with offline.exclusive(config.library / "runtime/write.lock"), pytest.raises(SystemExit):
            invoke("retrieve", "--preview-id", identity)
        atomic_json(gate.journal, {**result, "baseline": "unknown"})
        with pytest.raises(SystemExit):
            invoke("retrieve", "--preview-id", identity)
        atomic_json(gate.journal, result)
        checked = invoke("retrieve", "--preview-id", identity)
        protected = read_package(Path(item["protection"]))
        assert checked["candidate_notes"] and checked["protected_notes"] and checked["originals"]
        directory = Path(item["protection"]).parent
        for answer in ("", checked["confirmation"][-10:]):
            with (patch("builtins.input", side_effect=["10", answer, "0"]), redirect_stdout(StringIO()),
                  patch.object(sys, "argv", ["GuLuNote.Cli.exe", "maintenance"])):
                entry.main()
            copies = list(directory.glob("retrieved-*"))
            assert len(copies) == int(bool(answer))
        assert read_package(copies[0] / "before.zip") == protected
        for row in protected[1]["notes"]:
            assert (copies[0] / (row["id"] + ".md")).read_bytes() == row["markdown"].encode()
        for name, content in protected[2].items():
            assert (copies[0] / name).read_bytes() == content
        assert current(active) == before and gate.read_active() == result["new"]
        assert read(gate.journal) == result and not gate.intent.exists()
        active.engine.dispose()
        print("OK", mode, "two starts 423, conflict held, keyboard cancel/retrieve, original bytes match")
        spawn.assert_not_called()
        assert start.call_count == stop.call_count
    owner.processes.close()
    exercise_initialization(db, bundle, schemas[2:4])


def exercise_initialization(db, bundle, names):
    from app.desktop.upgrade import recover

    for index, name in enumerate(names):
        root = db.config.root.parent / ("fresh-" + str(index))
        assert "test" in root.parts and not root.exists() and db.config.mode == "test"
        assert name.startswith("gulunote_test_")
        for folder in ("runtime", "mysql", "library"):
            (root / folder).mkdir(parents=True)
        url = make_url(db.config.db_url).set(database=name)
        cfg = replace(db.config, root=root / "library", db_url=url.render_as_string(hide_password=False))
        config = SimpleNamespace(root=root, library=cfg.root, bundle=bundle, path=root / "config/runtime.json",
                                 values=dict(installation_id="fixture", mysql_schema=name, mysql_port=1))
        atomic_json(config.path, config.values)
        starts = []

        def start(mysql, *, initialize_empty):
            starts.append(initialize_empty)
            with db.engine.connect() as conn:
                mysql.data = Path(conn.exec_driver_sql("SELECT @@datadir").scalar_one())

        def save():
            if index:
                atomic_json(config.path, config.values)
            raise RuntimeError("interrupted config")

        config.save = save
        with (patch.object(offline, "DesktopConfig", return_value=config),
              patch.object(PrivateMySQL, "start", start), patch.object(PrivateMySQL, "stop"),
              patch.object(offline, "connection_config", return_value=cfg),
              patch("app.desktop.upgrade.connection_config", return_value=cfg)):
            unknown = root / "mysql/unknown"
            unknown.touch()
            with pytest.raises(SystemExit, match="empty directories"):
                invoke("initialize", "--confirm", "NEW")
            unknown.unlink()
            assert not starts
            with pytest.raises(SystemExit, match="interrupted config"):
                invoke("initialize", "--confirm", "NEW")
            config.values = read(config.path)
            assert bool(config.values.get("active_version")) == bool(index)
            with pytest.raises(RuntimeError, match="NEW"):
                recover(config)
            assert invoke("records")["initialization"] == "initialized"
            fresh = Database(cfg)
            snapshot = current(fresh)
            path = root / "runtime/new-library.json"
            saved = read(path)
            atomic_json(path, {**saved, "proof": {}})
            with pytest.raises(SystemExit, match="changed"):
                invoke("initialize", "--confirm", "NEW")
            atomic_json(path, saved)
            config.save = lambda: atomic_json(config.path, config.values)
            with (patch("builtins.input", side_effect=["1", "NEW", "0"]), redirect_stdout(StringIO()),
                  patch.object(sys, "argv", ["GuLuNote.Cli.exe", "maintenance"])):
                entry.main()
            assert read(path)["phase"] == "completed"
            assert starts == [True, False, False]
            for _ in range(2):
                config.values = read(config.path)
                recover(config)
                owner = Lifecycle(config)
                owner.child_command = lambda command: migrate(cfg=cfg)
                owner.check_upgrade()
                owner.processes.close()
                assert config.values["active_version"] == __version__ and current(fresh) == snapshot
            fresh.engine.dispose()
            print("OK init interruption", "after" if index else "before", "config, verified twice")
