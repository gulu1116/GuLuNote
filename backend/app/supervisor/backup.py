"""Offline maintenance backup/restore. Never execute SQL from a package."""

from contextlib import contextmanager
from pathlib import Path
import argparse
import json

from app import __version__
from app.platform.files import file_sha256
from app.core.config import Config
from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.db import Database
from app.infrastructure.schema import metadata as metadata
from app.infrastructure.runtime_gate import atomic_json
from app.modules.transfer.archive import pack
from app.platform import locks
from .inventory import capture, encode as encode, read_package, OLD, strip_authority


def models():
    import importlib

    for module in ["catalog", "notes", "assets", "search", "tasks", "projects", "resources", "templates", "reminders", "routines", "writing", "occasions", "captures", "ai", "transfer"]:
        importlib.import_module("app.modules." + module + ".schema")


@contextmanager
def maintenance(db, operation, recovery=None):
    root = db.config.root
    with open(root / "runtime/instance.lock", "a") as instance:
        try:
            locks.flock(instance, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("请先停止应用；备份/恢复需离线维护，不能与运行实例并行")
        require(not db.gate.intent.exists(), "MAINTENANCE", "上次维护尚未处理，请检查journal", 423)
        atomic_json(db.gate.intent, {"operation": operation, **(recovery or {})})
        with open(root / "runtime/write.lock", "a") as lock:
            locks.flock(lock, locks.LOCK_EX)
            try:
                yield
            except Exception as error:
                if operation == "cutover":
                    atomic_json(
                        root / "runtime/maintenance-error.json",
                        {
                            "id": recovery["id"],
                            "code": getattr(error, "code", type(error).__name__),
                            "action": "Inspect the journal and verify before retrying",
                        },
                    )
                if operation == "backup" or (
                    operation == "cutover"
                    and db.gate.read_active() == db.gate.original
                    and not (root / "backups" / recovery["id"] / "journal.json").exists()
                ):
                    db.gate.intent.unlink(missing_ok=True)
                raise
            else:
                db.gate.intent.unlink(missing_ok=True)


def recover_maintenance(config, *, source_factory=None):
    """Called only by the instance-lock owner, before starting API/worker."""
    intent = config.root / "runtime/maintenance.json"
    if not intent.exists():
        return
    intent_data = json.loads(intent.read_text(encoding="utf-8"))
    operation = intent_data.get("operation")
    if operation == "backup":
        atomic_json(config.root / "runtime/backup-journal.json", {"phase": "interrupted"})
        intent.unlink()
        return
    from .cutover import recover

    with open(config.root / "runtime/write.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX)
        recover(config, intent_data, source_factory=source_factory)


def backup(db, target):
    db.gate.check()
    root = db.config.root
    absolute = target.absolute()
    require(
        not target.is_symlink()
        and absolute.resolve() == absolute
        and (not absolute.is_relative_to(root) or absolute.parent == root / "backups"),
        "INVALID_BACKUP",
        "Choose a separate backup destination",
        422,
    )
    models()
    journal = db.config.root / "runtime/backup-journal.json"
    with maintenance(db, "backup"):
        atomic_json(journal, {"phase": "collecting"})
        require(
            db.gate.read_active() == db.gate.original, "MAINTENANCE", "Active suite changed", 423
        )
        with db.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            snapshot = capture(conn, db.asset_root)
            db.identity(conn)
        publish_backup(snapshot, target)
        atomic_json(journal, {"phase": "completed", "sha256": file_sha256(target)})
    return target


def publish_backup(snapshot, target, *, program=None):
    from copy import deepcopy

    schema, tables, originals = snapshot
    tables = deepcopy(tables)
    files = dict(originals)
    strip_authority(tables)
    counts = {name: len(rows) for name, rows in tables.items()}
    files["database.json"] = json.dumps(tables, ensure_ascii=False, separators=(",", ":")).encode()
    # Human-auditable data export, not an executable restore input.
    lines = ["-- GuLuNote data export; restore uses validated database.json only."]
    for name, rows in tables.items():
        for r in rows:
            values = []
            for value in r.values():
                if value is None:
                    values.append("NULL")
                elif isinstance(value, bool):
                    values.append("1" if value else "0")
                elif isinstance(value, (int, float)):
                    values.append(str(value))
                else:
                    if isinstance(value, dict) and set(value) == {"$date"}:
                        value = value["$date"]
                    elif isinstance(value, (dict, list)):
                        value = json.dumps(value, ensure_ascii=False)
                    values.append("CONVERT(X'" + str(value).encode().hex() + "' USING utf8mb4)")
            lines.append(
                "INSERT INTO `"
                + name
                + "` ("
                + ",".join("`" + k + "`" for k in r)
                + ") VALUES ("
                + ",".join(values)
                + ");"
            )
    files["database.sql"] = "\n".join(lines).encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    pack(
        target,
        files,
        {
            "format": "gulunote-backup",
            "schema_revision": schema,
            "app_version": "0.4.1" if schema == OLD else (program or __version__),
            "created_at": iso(now()),
            "counts": counts,
            "restore_encoding": "typed-json-v1",
        },
        validate=read_package,
    )


def restore(db, source, confirm, *, report=None, candidate=None, trial=None, resume=False):
    from .cutover import prepare

    require(
        report and candidate and trial and isinstance(confirm, str),
        "CONFIRM_REQUIRED",
        "Preview first and specify isolated candidate and trial schemas",
        422,
    )
    return prepare(
        db, report, confirm, candidate=candidate, trial=trial, source=source, resume=resume
    )


def main():
    from .cutover import preview, release, confirm_rollback

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "backup",
            "upgrade",
            "restore",
            "rollback",
            "confirm-rollback",
            "release",
            "recover",
        ],
    )
    parser.add_argument("path", type=Path, nargs="?")
    parser.add_argument("--preview-id")
    parser.add_argument("--confirm")
    parser.add_argument("--candidate")
    parser.add_argument("--trial")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    config = Config.load()
    if args.action == "recover":
        config.prepare()
        with open(config.root / "runtime/instance.lock", "a") as instance:
            locks.flock(instance, locks.LOCK_EX | locks.LOCK_NB)
            recover_maintenance(config)
        return
    if args.action in ("restore", "backup", "rollback") and not args.path:
        parser.error("Supply the package path")
    if args.action in ("release", "confirm-rollback") or args.confirm:
        if not args.preview_id:
            parser.error("Supply the preview ID")
    db = Database(config)
    try:
        if args.action == "backup":
            backup(db, args.path)
            print("Backup verified")
        elif args.action == "confirm-rollback":
            print(json.dumps(confirm_rollback(db, args.preview_id, args.confirm)))
        elif args.action == "release":
            release(db, args.preview_id)
            print("Cutover verified")
        elif args.confirm:
            report = {
                "preview_id": args.preview_id,
                "confirmation": args.confirm,
                "mode": args.action,
                "active": db.gate.read_active(),
            }
            if args.path:
                report["package"] = file_sha256(args.path)
            print(
                json.dumps(
                    restore(
                        db,
                        args.path,
                        args.confirm,
                        report=report,
                        candidate=args.candidate,
                        trial=args.trial,
                        resume=args.resume,
                    )
                )
            )
        else:
            print(json.dumps(preview(db, args.action, args.path)))
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    main()
