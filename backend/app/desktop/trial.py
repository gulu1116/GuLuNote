"""Run only the pinned source build's migration and backup tools on an isolated copy."""

import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import UUID

from app.core.types import digest
from app.infrastructure.db import Database
from app.supervisor.cutover import read
from app.supervisor.inventory import HEAD, OLD, inventory, read_package, valid
from .build_identity import fingerprint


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


class Trial:
    def __init__(self, config, mysql, revision, mode):
        self.mode = mode
        version = config.values["active_version"]
        manifest = read(config.bundle / "payload-manifest.json")
        pins = manifest.get("trial_builds", [])
        versions = config.bundle.parent.parent
        slot = config.values.get("active_build")
        matches = []
        for directory in [versions / version, *versions.glob(version + "-b*")]:
            if not directory.is_dir() or (slot and directory.name != slot):
                continue
            source = fingerprint(directory)
            if (source["version"] == version and source["schema"] == revision
                    and (source in pins or (directory == config.bundle.parent and slot == directory.name))):
                matches.append((directory, source))
        valid(len(matches) == 1, "Missing or ambiguous approved source build")
        self.directory, self.identity = matches[0]
        self.mysql = mysql
        self.target = config.bundle.parent.name

    def verify(self):
        valid(disconnected(), "Disconnect network adapters before legacy trial")
        valid(fingerprint(self.directory) == self.identity, "Source build changed")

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
            revision, rows, files = read_package(root / "backups/readback.zip")
            valid(revision == snapshot[0] and inventory(rows, files) == inventory(*snapshot[1:]),
                  "Source build readback mismatch")
            return digest(inventory(rows, files))


class SourceDatabase(Database):
    """Version handoff is restricted to this installed offline source reader."""

    def __init__(self, cfg, config, mysql):
        super().__init__(cfg)
        try:
            from app.supervisor.backup import models
            from app.supervisor.inventory import schema

            models()
            with self.engine.connect() as connection:
                revision = schema(connection)
            self.trial_program = Trial(config, mysql, revision, cfg.mode)
            active = self.gate.original
            if active.get("cutover"):
                valid(str(UUID(active["cutover"])) == active["cutover"], "Invalid source operation")
                previous = cfg.root / "backups" / active["cutover"] / "journal.json"
                released = read(previous)
                journal = read(self.gate.journal)
                if journal != released:
                    # A power loss can leave a switching journal over the old active pointer.
                    intent = read(self.gate.intent)
                    valid(intent["operation"] == "cutover" and intent["old"] == active
                          and intent["id"] == journal["id"] and journal["old"] == active
                          and journal["phase"] == "switching", "Uncertain installation journal")
                valid(released["new"] == active and released["phase"] == "released"
                      and released["id"] == active["cutover"]
                      and active["version"] == self.trial_program.identity["version"]
                      and active.get("build", self.trial_program.directory.name)
                      == self.trial_program.directory.name and active["revision"] == HEAD,
                      "Cannot prove original activation")
        except BaseException:
            self.engine.dispose()
            raise

    def identity(self, conn):
        return self._identity(conn, self.trial_program.identity["version"])
