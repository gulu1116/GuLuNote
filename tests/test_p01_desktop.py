"""Windows 启动器替身与真实隔离配置。只对专属临时 test 根和可弃库调用。"""

from contextlib import redirect_stdout
from dataclasses import replace
import errno
from io import StringIO
import hashlib
import subprocess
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


def installation(root):
    encoded = json.dumps(dict(version=__version__, schema_revision=HEAD)).encode()
    cli = hashlib.sha256(b"").hexdigest()
    manifest = hashlib.sha256(encoded).hexdigest()
    slot = __version__ + "-b" + cli[:16] + manifest[:16]
    bundle = root / "versions" / slot / "_internal"
    bundle.mkdir(parents=True)
    (bundle / "payload-manifest.json").write_bytes(encoded)
    (bundle.parent / "GuLuNote.Cli.exe").touch()
    atomic_json(root / "installed.json", dict(version=__version__, slot=slot, cli=cli, manifest=manifest))
    return bundle


def test_stable_launcher_and_schema_guard(tmp_path):
    windows = Path("packaging/windows")
    bootstrap = runpy.run_path(str(windows / "bootstrap.py"))
    bind_build = runpy.run_path(str(windows / "console.py"))["bind_build"]
    cli = tmp_path / "GuLuNote.Cli.exe"
    bundle = installation(tmp_path)
    target = bundle.parent / cli.name
    manifest = bundle / "payload-manifest.json"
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
    assert 'versions\\{#BuildSlot}' in (windows / "installer.iss").read_text()
    assert 'collect_submodules("app")' in (windows / "gulunote.spec").read_text()


def test_frozen_public_entry(tmp_path):
    windows = Path("packaging/windows")
    cli = tmp_path / "GuLuNote.Cli.exe"
    bundle = installation(tmp_path)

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


def test_installed_roles_cannot_confirm_or_force_new():
    with patch("app.desktop.roles.main") as run:
        for args in (["backup", "upgrade", "--confirm", "x"], ["migrate", "--initialize-empty"]):
            with patch.object(sys, "argv", ["cli", "_run", *args]), pytest.raises(SystemExit):
                entry.main()
        run.assert_not_called()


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


def test_retrieval_verifies_all_files_before_publishing(tmp_path):
    from app.desktop import retrieval
    from app.platform.files import durable_write

    def damage_earlier_file(path, data):
        durable_write(path, data)
        if path.name == "before.zip":
            (path.parent / "note.md").write_bytes(b"damaged")

    notes = [{"id": "note", "markdown": "正文"}]
    with (patch.object(retrieval, "durable_write", damage_earlier_file),
          pytest.raises(RuntimeError, match="incomplete-retrieval-")):
        retrieval.publish(tmp_path, notes, {}, b"package")
    with (patch.object(retrieval, "durable_replace", side_effect=KeyboardInterrupt),
          pytest.raises(RuntimeError, match="incomplete-retrieval-")):
        retrieval.publish(tmp_path, notes, {}, b"package")
    assert not list(tmp_path.glob("retrieved-*"))
    assert len(list(tmp_path.glob("incomplete-retrieval-*"))) == 2
    with patch.object(retrieval, "uid", return_value="fixed"):
        first = retrieval.publish(tmp_path, notes, {}, b"original")
        with pytest.raises(RuntimeError, match="incomplete-retrieval-fixed"):
            retrieval.publish(tmp_path, notes, {}, b"collision")
        assert (first / "before.zip").read_bytes() == b"original"


PRE_SLOT = "74675c77920a38f11a309cc2d0e37d45c6a9b68a"


def test_approved_slot_cannot_replace_missing_activation(tmp_path):
    from app.core.types import uid
    from app.desktop.build_identity import fingerprint
    from app.desktop.trial import Trial
    from app.infrastructure.runtime_gate import RuntimeGate

    version = "0.4.1"
    bundle = installation(tmp_path)
    config = SimpleNamespace(bundle=bundle, values={"active_version": version}, path=tmp_path / "runtime.json")
    atomic_json(config.path, config.values)
    gate = RuntimeGate(tmp_path)
    active = dict(cutover=uid(), version=version, revision=HEAD)
    released = dict(id=active["cutover"], phase="released", new=active)
    atomic_json(gate.active, active)
    atomic_json(gate.journal, released)
    atomic_json(tmp_path / "backups" / active["cutover"] / "journal.json", released)
    gate = RuntimeGate(tmp_path)
    replacement = bundle.parent.parent / (version + "-b" + "1" * 32)
    atomic_json(replacement / "_internal/payload-manifest.json", dict(
        version=version, schema_revision=HEAD, dirty=False, source_commit="f" * 40, trial_builds=[]))
    (replacement / "GuLuNote.Cli.exe").write_bytes(b"replacement")
    atomic_json(bundle / "payload-manifest.json", dict(trial_builds=[fingerprint(replacement)]))
    with pytest.raises(Problem, match="Missing historical source directory"):
        Trial(config, gate, None, HEAD, "test")
    replacement.rename(replacement.with_name(version))
    with pytest.raises(Problem, match="Missing source build slot"):
        Trial(config, gate, None, HEAD, "test")
    atomic_json(gate.journal, {**released, "phase": "verified"})
    with pytest.raises(Problem, match="Uncertain installation journal"):
        Trial(config, gate, None, HEAD, "test")
    gate.journal.unlink()
    with pytest.raises(Problem, match="Missing activation journal"):
        Trial(config, gate, None, HEAD, "test")


def test_legacy_playwright_marker_preserves_preview_identity(tmp_path):
    from app.desktop.build_identity import fingerprint
    from app.desktop.trial import Trial
    from app.infrastructure.runtime_gate import RuntimeGate

    bundle = installation(tmp_path)
    config = SimpleNamespace(bundle=bundle, values={"active_version": "0.4.1"}, path=tmp_path / "runtime.json")
    atomic_json(config.path, config.values)
    gate = RuntimeGate(tmp_path)
    source = bundle.parent.parent / "0.4.1"
    manifest = source / "_internal/payload-manifest.json"
    target = bundle / "payload-manifest.json"
    marker = source / "_internal/playwright/chromium-1148/DEPENDENCIES_VALIDATED"
    marker.parent.mkdir(parents=True)
    cli = source / "GuLuNote.Cli.exe"
    cli.write_bytes(b"legacy")
    original = dict(version="0.4.1", schema_revision=OLD, dirty=False,
                    source_commit="377c7d78525538f39a483de94f93af3a9777d2c7")
    atomic_json(manifest, original)
    pin = fingerprint(source)
    atomic_json(target, dict(trial_builds=[pin]))

    def trial():
        return Trial(config, gate, None, OLD, "test")

    before = trial()
    assert before.identity == pin
    marker.touch()
    marked = trial()
    assert marked.identity == fingerprint(source) and marked.identity["bundle"] != pin["bundle"]
    with patch("app.desktop.trial.disconnected", return_value=True):
        with pytest.raises(Problem, match="Source build changed"):
            before.verify()
        marker.unlink()
        with pytest.raises(Problem, match="Source build changed"):
            marked.verify()

    def refused():
        with pytest.raises(Problem, match="Original build not approved"):
            trial()

    marker.write_bytes(b"x")
    refused()
    marker.write_bytes(b"")
    other = marker.with_name("other")
    marker.rename(other)
    refused()
    marker.touch()
    refused()
    other.unlink()
    cli.write_bytes(b"changed")
    refused()
    cli.write_bytes(b"legacy")
    atomic_json(target, dict(trial_builds=[]))
    refused()
    marker.unlink()
    external = tmp_path / "external"
    external.touch()
    atomic_json(target, dict(trial_builds=[pin]))
    marker.hardlink_to(external)
    refused()
    marker.unlink()
    marker.symlink_to(external)
    with pytest.raises(ValueError, match="Unexpected build link"):
        trial()
    marker.unlink()
    atomic_json(manifest, {**original, "source_commit": "e" * 40})
    atomic_json(target, dict(trial_builds=[fingerprint(source)]))
    marker.touch()
    refused()


def historical_suite(db, name, version, slot=None):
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
    if slot:
        info["build"] = slot
    info["asset_root"] = "stores/" + info["generation"] + "/attachments"
    base, _ = build(db, read_package(package), info, folder, at=now())
    record = dict(id=identity, phase="released", baseline=digest(base), new=info,
                  protected=sha(package.read_bytes()))
    atomic_json(folder / "baseline.json", base)
    atomic_json(folder / "journal.json", record)
    atomic_json(db.gate.journal, record)
    atomic_json(db.gate.active, info)


def source_process(command, *, cwd, env, **kwargs):
    """Replace Windows process creation only. Run the pinned Python roles on the test socket."""
    assert command[0] == str(cwd / "GuLuNote.Cli.exe") and command[1] == "_run"
    assert env["GULUNOTE_MODE"] == "test" and "test" in Path(env["GULUNOTE_DATA_ROOT"]).parts
    url = make_url(env["GULUNOTE_DB_URL"])
    assert url.database.startswith("gulunote_test_") and url.username.startswith("gltrial")
    assert "unix_socket" in url.query
    source = read(cwd / "_internal/payload-manifest.json")
    base = "/src/legacy" if source["schema_revision"] == OLD else "/src"
    if source["source_commit"] == PRE_SLOT:
        base = "/src/pre-slot"
    env["PYTHONPATH"] = base + "/backend:/tmp/deps"
    script = ("import app; app.__version__='0.4.1'; "
              "from app.desktop.entry import main; main()")
    result = subprocess.run([sys.executable, "-c", script, *command[1:]], cwd=base, env=env,
                            capture_output=True, timeout=100)
    if result.returncode:
        if source["source_commit"] == PRE_SLOT:
            assert b"Unknown runtime role" in result.stderr and command[2:] == ["trial-schema"]
            raise RuntimeError("Original CLI does not support trial-schema")
        print("Trial error", result.stderr.decode().splitlines()[-1].split(":")[0], file=sys.stderr)
        raise RuntimeError("Source process failed")
    print("OK trial", source["schema_revision"], command[2], "test socket only", file=sys.stderr)


def exercise_desktop(db, schemas, credentials, mode="upgrade", *, with_receipt=True):
    from app.desktop.build_identity import fingerprint

    root = db.config.root.parent / "desktop"
    assert "test" in root.parts and not root.exists()
    # A used source has operation receipts. They are intentionally absent from trial packages.
    from app.infrastructure.schema import receipts
    from app.core.types import uid

    used = with_receipt and mode in ("upgrade", "restore")
    if used:
        assert db.config.mode == "test" and db.engine.url.database.startswith("gulunote_test_")
        lib = current(db)[1]["libraries"][0]
        with db.engine.begin() as conn:
            conn.execute(receipts.insert().values(
                library_id=lib["id"], epoch=lib["epoch"], operation_id=uid(),
                http_status=200, request_hash="a" * 64, response_json={"applied": True},
            ))
    bundle = installation(root)
    (root / "runtime").mkdir()
    old = "0.4.1"
    previous = bundle.parent.parent / old / "GuLuNote.Cli.exe"
    pins = []
    for revision in (OLD, HEAD):
        folder = bundle.parent.parent / (old if revision == OLD else "staged")
        atomic_json(folder / "_internal/payload-manifest.json", dict(
            version=old, schema_revision=revision, dirty=False,
            source_commit="377c7d78525538f39a483de94f93af3a9777d2c7" if revision == OLD else "f" * 40))
        (folder / previous.name).write_bytes(revision.encode())
        if revision == HEAD:
            cli = hashlib.sha256((folder / previous.name).read_bytes()).hexdigest()
            payload = hashlib.sha256((folder / "_internal/payload-manifest.json").read_bytes()).hexdigest()
            slot = old + "-b" + cli[:16] + payload[:16]
            folder = folder.rename(folder.with_name(slot))
        pins.append(fingerprint(folder))
    atomic_json(bundle / "payload-manifest.json", dict(version=__version__, schema_revision=HEAD,
                files=[], dirty=False, source_commit="e" * 40, trial_builds=pins))
    # Use the slot of the actual fixture manifest, including its trial pins.
    manifest = hashlib.sha256((bundle / "payload-manifest.json").read_bytes()).hexdigest()
    slot_name = __version__ + "-b" + fingerprint(bundle.parent)["cli"][:16] + manifest[:16]
    bundle = bundle.parent.rename(bundle.parent.with_name(slot_name)) / "_internal"
    config = SimpleNamespace(root=root, bundle=bundle, library=db.config.root, path=root / "config/runtime.json",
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
          patch.object(PrivateMySQL, "trial_credentials", credentials),
          patch("app.platform.processes.ProcessTree.run", side_effect=source_process) as processes,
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
        config.values["active_version"] = old
        atomic_json(config.path, config.values)
        raw = previous.read_bytes()
        previous.unlink()
        with pytest.raises(SystemExit):
            invoke("upgrade")
        previous.write_bytes(b"wrong executable")
        with pytest.raises(SystemExit):
            invoke("upgrade")
        previous.write_bytes(raw)
        source_manifest = previous.parent / "_internal/payload-manifest.json"
        info = read(source_manifest)
        atomic_json(source_manifest, {**info, "version": "8.8.8"})
        with pytest.raises(SystemExit):
            invoke("upgrade")
        atomic_json(source_manifest, info)
        print("OK missing, altered CLI and mismatched source version refused")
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
        if mode in ("rollback", "handoff", "unsupported"):
            marked = mode != "unsupported"
            historical_suite(db, schemas[-2], old, slot if marked else None)
            if marked:
                config.values["active_build"] = slot
                atomic_json(config.path, config.values)
            if old != __version__:
                with pytest.raises((Problem, RuntimeError), match="Active suite mismatch|活动构建不匹配"):
                    owner.check_upgrade()
            if not marked:
                exercise_pre_slot(db, config, previous, pins[1], prepare, allocate, processes)
                return
            exercise_marked_source(db, config, slot)
            report = invoke("rollback" if mode == "rollback" else "upgrade")
            assert report["schema"] == HEAD and report["program"] == old and report["source_build"] == pins[1]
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
        exact = next(p for p in bundle.parent.parent.glob("*/GuLuNote.Cli.exe")
                     if p.read_bytes() == report["schema"].encode())
        exact.write_bytes(b"changed after preview")
        with pytest.raises(SystemExit):
            prepare("prepare", report)
        exact.write_bytes(report["schema"].encode())
        with patch("app.desktop.trial.disconnected", return_value=False), pytest.raises(SystemExit):
            prepare("prepare", report)
        allocate.assert_not_called()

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
        assert allocate.call_count == 2 and processes.call_count == 3
        assert result["trial_readback"] and result["source_build"] == report["source_build"]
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
        exercise_retrieval_failure(active, directory, checked, copies[0])
        assert current(active) == before and gate.read_active() == result["new"]
        assert read(gate.journal) == result and not gate.intent.exists()
        args = ("release", "--preview-id", identity)
        assert not before[1]["operation_receipts"] and not protected[1]["operation_receipts"]
        if used:
            assert result["trial_readback"] != result["source"]
            print("OK source retains receipts, trial matches sanitized backup")
        with patch("app.desktop.trial.disconnected", return_value=False), pytest.raises(SystemExit):
            invoke(*args)
        with offline.exclusive(config.library / "runtime/write.lock"), pytest.raises(SystemExit):
            invoke(*args)
        permission = invoke(*args)
        if mode in ("upgrade", "restore"):
            assert bool(current(db)[1]["operation_receipts"]) == used
            for file in (directory / "before.zip", next(db.asset_root.glob("*/original")),
                         next((directory / "trial-originals").glob("*/original"))):
                raw = file.read_bytes()
                try:
                    file.write_bytes(raw + b"changed")
                    with pytest.raises(SystemExit):
                        invoke(*args, "--confirm", permission["confirmation"])
                finally:
                    file.write_bytes(raw)
            print("OK original file, package and trial damage refused", used)
        assert permission["confirmation"] not in (checked["confirmation"], report["confirmation"])
        with pytest.raises(SystemExit):
            invoke(*args, "--confirm", checked["confirmation"])
        extra = bundle / "unexpected"
        extra.touch()
        with pytest.raises(SystemExit):
            invoke(*args, "--confirm", permission["confirmation"])
        extra.unlink()
        raw = exact.read_bytes()
        exact.write_bytes(b"source changed")
        with pytest.raises(SystemExit):
            invoke(*args, "--confirm", permission["confirmation"])
        exact.write_bytes(raw)
        with patch("builtins.input", side_effect=["11", "", "0"]), redirect_stdout(StringIO()):
            offline.menu()
        assert read(gate.journal) == result and not gate.intent.exists()
        if mode == "rollback":
            def interrupt_release(path, data):
                if path == directory / "journal.json":
                    raise RuntimeError("release interrupted")
                atomic_json(path, data)

            with patch("app.desktop.release.atomic_json", interrupt_release), pytest.raises(SystemExit):
                invoke(*args, "--confirm", permission["confirmation"])
            assert gate.intent.exists()
            with pytest.raises(Problem):
                gate.check()
            invoke("recover")
            assert not gate.intent.exists()
        else:
            with (patch("builtins.input", side_effect=["11", permission["confirmation"][-10:], "0"]),
                  redirect_stdout(StringIO())):
                offline.menu()
        gate.check()
        issued = read(gate.journal)
        assert issued["phase"] == "released" and issued == read(directory / "journal.json")
        assert invoke(*args, "--confirm", permission["confirmation"])["phase"] == "released"
        with pytest.raises(SystemExit):
            invoke(*args, "--confirm", "wrong")
        assert current(active) == before and read(gate.journal) == issued
        print("OK release only after explicit fresh approval, replay unchanged")
        active.engine.dispose()
        print("OK", mode, "two starts 423, conflict held, keyboard cancel/retrieve, original bytes match")
        spawn.assert_not_called()
        assert start.call_count == stop.call_count
    owner.processes.close()
    exercise_initialization(db, bundle, schemas[2:4])


def historical_state(db):
    from app.supervisor.candidate import isolated
    from app.supervisor.inventory import capture

    gate = db.gate
    active = gate.read_active()
    history = gate.root / "backups" / active["cutover"]
    files = [gate.active, gate.journal, history / "journal.json", history / "before.zip"]
    with isolated(db, active["db_schema"]) as engine, engine.connect() as conn:
        snapshot = capture(conn, gate.root / active["asset_root"])
    return snapshot, [(path.stat().st_mtime_ns, path.read_bytes()) for path in files]


def exercise_marked_source(db, config, slot):
    from app.desktop.build_identity import fingerprint
    from app.desktop.trial import Trial
    from app.infrastructure.runtime_gate import RuntimeGate

    baseline = historical_state(db)
    config.values.pop("active_build")
    for override in ({}, {"active_build": "0.4.1-b" + "0" * 32}):
        with patch.dict(config.values, override):
            atomic_json(config.path, config.values)
            with pytest.raises(SystemExit, match="Conflicting source build records"):
                invoke("upgrade")
            assert historical_state(db) == baseline
    config.values["active_build"] = slot
    atomic_json(config.path, config.values)
    program = Trial(config, RuntimeGate(config.library), None, HEAD, "test")
    manifest = config.bundle / "payload-manifest.json"
    target = read(manifest)
    cli = program.directory / "GuLuNote.Cli.exe"
    raw = cli.read_bytes()
    cli.write_bytes(b"other approved CLI")
    atomic_json(manifest, {**target, "trial_builds": [fingerprint(program.directory)]})
    with pytest.raises(SystemExit, match="Source build slot mismatch"):
        invoke("upgrade")
    cli.write_bytes(raw)
    with pytest.raises(Problem, match="Original build not approved"):
        program.verify()
    atomic_json(manifest, target)
    atomic_json(config.path, {**config.values, "active_build": None})
    with pytest.raises(Problem, match="Activation records changed"):
        program.verify()
    atomic_json(config.path, config.values)
    assert historical_state(db) == baseline
    print("OK missing, conflicting, wrong slot, withdrawn approval and changed config refused")


def exercise_pre_slot(db, config, previous, replacement, prepare, allocate, processes):
    """未分槽的 0017 安装。另一份同版本程序从未启用。"""
    from sqlalchemy import inspect
    from app.desktop.build_identity import fingerprint
    from app.supervisor.candidate import isolated

    active = db.gate.read_active()
    assert "build" not in active and "active_build" not in config.values
    baseline = historical_state(db)
    manifest = config.bundle / "payload-manifest.json"
    target = read(manifest)
    previous.write_bytes(b"pre-slot CLI")
    atomic_json(previous.parent / "_internal/payload-manifest.json", dict(
        version=active["version"], schema_revision=HEAD, dirty=False, source_commit=PRE_SLOT))
    original = fingerprint(previous.parent)
    atomic_json(manifest, {**target, "trial_builds": [replacement]})
    with pytest.raises(SystemExit, match="Original build not approved"):
        invoke("upgrade")
    assert historical_state(db) == baseline
    unseen = previous.parent.rename(previous.parent.with_name("unavailable"))
    with pytest.raises(SystemExit, match="Missing historical source directory"):
        invoke("upgrade")
    unseen.rename(previous.parent)
    config.values["active_build"] = next(p.name for p in previous.parent.parent.glob("0.4.1-b*"))
    atomic_json(config.path, config.values)
    with pytest.raises(SystemExit, match="Conflicting source build records"):
        invoke("upgrade")
    config.values.pop("active_build")
    atomic_json(config.path, config.values)
    assert historical_state(db) == baseline
    print("OK unmarked 0017, replacement alone approved, missing original or pointer slot refused")
    atomic_json(manifest, {**target, "trial_builds": [original]})
    report = invoke("upgrade")
    assert report["source_build"] == original
    allocate.assert_not_called()
    processes.assert_not_called()
    with pytest.raises(SystemExit, match="Original CLI does not support trial-schema"):
        prepare("prepare", report)
    assert processes.call_count == 1 and processes.call_args.kwargs["cwd"] == previous.parent
    item = next(r for r in invoke("records")["requests"] if r["preview"] == report)
    for name in ("candidate_schema", "trial_schema"):
        with isolated(db, item[name]) as engine:
            assert not inspect(engine).get_table_names()
    assert historical_state(db) == baseline and Path(item["protection"]).is_file()
    print("OK pre-slot 74675c7 unsupported, both databases empty, original and history unchanged")


def exercise_retrieval_failure(active, directory, checked, existing):
    from app.platform.files import durable_write
    from app.supervisor.candidate import isolated
    from app.supervisor.inventory import capture

    preview = read(directory / "preview.json")
    args = ("retrieve", "--preview-id", directory.name, "--confirm", checked["confirmation"])

    def contents(folder):
        return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def state():
        with isolated(active, preview["database"]) as engine, engine.connect() as conn:
            original = capture(conn, active.config.root / preview["asset_root"])
        evidence = [active.gate.active, active.gate.journal, directory / "journal.json",
                    directory / "before.zip", *existing.rglob("*")]
        return original, current(active), {
            p: (p.stat().st_mtime_ns, p.read_bytes()) for p in evidence if p.is_file()
        }

    expected = contents(existing)
    baseline = state()

    def no_space(path, data):
        if path.name == "before.zip":
            assert contents(path.parent) == {k: v for k, v in expected.items() if k.name != path.name}
            raise OSError(errno.ENOSPC, "disk full")
        durable_write(path, data)

    with patch("app.desktop.retrieval.durable_write", no_space), pytest.raises(SystemExit) as error:
        invoke(*args)
    assert list(directory.glob("retrieved-*")) == [existing]
    partial, = directory.glob("incomplete-retrieval-*")
    assert str(partial) in str(error.value) and not (partial / "before.zip").exists()
    assert state() == baseline
    retry = Path(invoke(*args)["retrieved"])
    assert retry != existing and contents(retry) == expected
    assert set(directory.glob("retrieved-*")) == {existing, retry}
    assert state() == baseline
    print("OK", checked["mode"], "ENOSPC before.zip, incomplete only, retry identical, both suites unchanged")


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
