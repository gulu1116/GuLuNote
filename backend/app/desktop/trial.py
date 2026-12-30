"""Run only the pinned source build's migration and backup tools on an isolated copy."""

import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import UUID

from app.platform.files import file_sha256
from app.core.types import digest
from app.infrastructure.db import Database
from app.supervisor.cutover import read
from app.supervisor.inventory import HEAD, OLD, SAFETY, inventory, read_package
from app.supervisor.validation import valid
from .build_identity import trial_identity


def disconnected():
    # Only the private loopback connection may be available during maintenance.
    if os.name != "nt":
        return {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("iphlpapi").GetIfTable
    size = wintypes.DWORD()
    if api(None, ctypes.byref(size), False) != 122:
        return False
    data = ctypes.create_string_buffer(size.value)
    if api(data, ctypes.byref(size), False):
        return False

    class Interface(ctypes.Structure):
        # MIB_IFROW, including the fixed-size traffic counters and description.
        _fields_ = [
            ("name", wintypes.WCHAR * 256), ("index", wintypes.DWORD),
            ("kind", wintypes.DWORD), ("mtu", wintypes.DWORD), ("speed", wintypes.DWORD),
            ("address_length", wintypes.DWORD), ("address", ctypes.c_ubyte * 8),
            ("admin", wintypes.DWORD), ("status", wintypes.DWORD),
            ("counters_and_length", wintypes.DWORD * 15), ("description", ctypes.c_ubyte * 256),
        ]

    offset = ctypes.sizeof(wintypes.DWORD)
    count = wintypes.DWORD.from_buffer(data).value
    if not count or size.value < offset + count * ctypes.sizeof(Interface):
        return False
    rows = (Interface * count).from_buffer(data, offset)
    return all(row.kind == 24 or row.status in (0, 1, 2) for row in rows)


def activated_directory(config, gate, revision):
    """Resolve the historical launcher path without consulting the approval list."""
    active = gate.original
    values = config.values
    valid(read(config.path) == values and gate.read_active() == active, "Activation records changed")
    version = values["active_version"]
    versions = config.bundle.parent.parent
    if "cutover" in active:
        valid(str(UUID(active["cutover"])) == active["cutover"], "Invalid source operation")
        previous = gate.root / "backups" / active["cutover"] / "journal.json"
        valid(previous.is_file() and gate.journal.is_file(), "Missing activation journal")
        released = read(previous)
        journal = read(gate.journal)
        if journal != released:
            # A power loss can leave a switching journal over the old active pointer.
            valid(gate.intent.is_file(), "Uncertain installation journal")
            intent = read(gate.intent)
            valid(intent["operation"] == "cutover" and intent["old"] == active
                  and intent["id"] == journal["id"] and journal["old"] == active
                  and journal["phase"] == "switching", "Uncertain installation journal")
        valid(released["new"] == active and released["phase"] == "released"
              and released["id"] == active["cutover"] and active["version"] == version
              and active["revision"] == revision and revision in (SAFETY, HEAD), "Cannot prove original activation")
        valid(("build" in active) == ("active_build" in values)
              and active.get("build") == values.get("active_build"), "Conflicting source build records")
    else:
        valid("build" not in active, "Missing activation journal")

    if "active_build" not in values:
        # Before build slots the installer and launcher used versions/<active_version> only.
        return versions / version
    slot = values["active_build"]
    valid(isinstance(slot, str) and re.fullmatch(re.escape(version) + r"-b[0-9a-f]{32}", slot),
          "Invalid source build slot")
    return versions / slot


class Trial:
    def __init__(self, config, gate, mysql, revision, mode):
        self.mode = mode
        self.config = config
        self.gate = gate
        self.revision = revision
        self.mysql = mysql
        self.target = config.bundle.parent.name
        self.directory, self.identity = self.source()

    def source(self):
        directory = activated_directory(self.config, self.gate, self.revision)
        version = self.config.values["active_version"]
        valid(directory.is_dir(), "Missing historical source directory")
        pins = read(self.config.bundle / "payload-manifest.json").get("trial_builds", [])
        source, approved = trial_identity(directory, pins)
        valid(source["version"] == version and source["schema"] == self.revision,
              "Source version or schema mismatch")
        payload = directory / "_internal/payload-manifest.json"
        if directory.name == version:
            valid("trial_builds" not in read(payload), "Missing source build slot")
        else:
            manifest = file_sha256(payload)
            valid(directory.name == version + "-b" + source["cli"][:16] + manifest[:16],
                  "Source build slot mismatch")
        current = directory == self.config.bundle.parent and "active_build" in self.config.values
        valid(approved or current, "Original build not approved")
        return directory, source

    def verify(self):
        valid(disconnected(), "Disconnect network adapters before legacy trial")
        valid(self.source() == (self.directory, self.identity), "Source build changed")

    def run(self, engine, path, *, create):
        self.verify()
        command = [str(self.directory / "GuLuNote.Cli.exe"), "_run"]
        if create:
            command += (["alembic", "upgrade", "head"] if self.identity["schema"] == OLD
                        else ["trial-schema"])
        else:
            command += ["backup", "backup", str(path / "backups/readback.zip")]
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP"}}
        with self.mysql.trial_credentials(engine, create=create) as url:
            env.update(GULUNOTE_MODE=self.mode, GULUNOTE_DATA_ROOT=str(path), GULUNOTE_DB_URL=url,
                       PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
            self.mysql.processes.run(command, cwd=self.directory, env=env, timeout=600,
                                     check=True, capture_output=True)
        self.verify()

    def create(self, engine, revision, directory):
        valid(revision == self.identity["schema"], "Source schema changed")
        with TemporaryDirectory(dir=directory) as temp:
            self.run(engine, Path(temp), create=True)

    def compare(self, engine, snapshot, directory):
        with TemporaryDirectory(dir=directory) as temp:
            root = Path(temp)
            shutil.copytree(directory / "trial-originals", root / "attachments")
            self.run(engine, root, create=False)
            revision, rows, files = read_package(root / "backups/readback.zip", retain_files=False)
            error = "Source build readback mismatch"
            valid(revision == snapshot[0], error)
            report = inventory(rows, files)
            valid(report == inventory(*snapshot[1:]), error)
            return digest(report)


class SourceDatabase(Database):
    """Version handoff is restricted to this installed offline source reader."""

    def __init__(self, cfg, config, mysql):
        super().__init__(cfg)
        try:
            from app.modules import models
            from app.supervisor.inventory import schema

            models()
            with self.engine.connect() as connection:
                revision = schema(connection)
            self.trial_program = Trial(config, self.gate, mysql, revision, cfg.mode)
            self.program_version = self.trial_program.identity["version"]
        except BaseException:
            self.engine.dispose()
            raise

    def identity(self, conn, *, identity_only=True):
        return super().identity(conn, identity_only=identity_only)
