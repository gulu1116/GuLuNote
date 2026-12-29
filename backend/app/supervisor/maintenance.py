"""Exclusive maintenance and verified package publication shared by backup and cutover."""

import json
from contextlib import contextmanager
from io import BytesIO

from app import __version__
from app.core.errors import require
from app.core.types import iso, now
from app.infrastructure.runtime_gate import atomic_json
from app.modules.transfer.archive import pack
from app.platform import locks
from .inventory import OLD, read_package, strip_authority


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


def sql_value(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict) and set(value) == {"$date"}:
        value = value["$date"]
    elif isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return f"CONVERT(X'{str(value).encode().hex()}' USING utf8mb4)"


def sql_export(tables):
    # One row at a time. The SQL is for human inspection only.
    output = BytesIO()
    output.write(b"-- GuLuNote data export; restore uses validated database.json only.")
    for name, rows in tables.items():
        for row in rows:
            columns = ",".join(f"`{key}`" for key in row)
            values = ",".join(map(sql_value, row.values()))
            output.write(f"\nINSERT INTO `{name}` ({columns}) VALUES ({values});".encode())
    return output.getvalue()


def publish_backup(snapshot, target, *, program=None):
    schema, tables, originals = snapshot
    tables = tables.copy()
    files = dict(originals)
    strip_authority(tables)
    counts = {name: len(rows) for name, rows in tables.items()}
    files["database.json"] = json.dumps(tables, ensure_ascii=False, separators=(",", ":")).encode()
    files["database.sql"] = sql_export(tables)
    del tables
    target.parent.mkdir(parents=True, exist_ok=True)

    def validate(path):
        # The archive is closed. Release both serialized database members before reading it back.
        files.clear()
        read_package(path)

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
        validate=validate,
    )
