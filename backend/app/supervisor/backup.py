"""Offline maintenance backup/restore. Never execute SQL from a package."""

from pathlib import Path
import argparse
import json

from app.platform.files import file_sha256
from app.core.config import Config
from app.core.errors import require
from app.infrastructure.db import Database
from app.modules import models
from app.infrastructure.runtime_gate import atomic_json
from app.platform import locks
from .inventory import capture
from .validation import valid
from .maintenance import maintenance, publish_backup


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
    valid(
        not target.is_symlink()
        and absolute.resolve() == absolute
        and (not absolute.is_relative_to(root) or absolute.parent == root / "backups"),
        "Choose a separate backup destination",
    )
    models()
    journal = db.config.root / "runtime/backup-journal.json"
    with maintenance(db, "backup"):
        atomic_json(journal, {"phase": "collecting"})
        require(
            db.gate.read_active() == db.gate.original, "MAINTENANCE", "Active suite changed", 423
        )
        with db.snapshot() as conn:
            snapshot = capture(conn, db.asset_root)
            db.identity(conn, identity_only=True)
        publish_backup(snapshot, target)
        atomic_json(journal, {"phase": "completed", "sha256": file_sha256(target)})
    return target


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
