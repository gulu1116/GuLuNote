"""Offline maintenance backup/restore. SQL in an uploaded package is never executed."""

from contextlib import contextmanager
from datetime import datetime, date
from pathlib import Path
import argparse
import fcntl
import json
import os
import subprocess
import sys
from sqlalchemy import select, create_engine, update, delete
from sqlalchemy.engine import make_url
from app.core.config import Config
from app.core.types import uid, iso, now
from app.core.errors import require
from app.infrastructure.db import Database
from app.infrastructure.schema import (
    metadata,
    libraries,
    jobs,
    receipts,
    cursors,
    changes,
    tombstones,
    heads,
)
from app.infrastructure.runtime_gate import atomic_json
from app.modules.transfer.archive import pack, unpack, verify, sha


def models():
    import importlib

    for module in ["catalog", "notes", "assets", "search", "tasks", "ai", "transfer"]:
        importlib.import_module("app.modules." + module + ".schema")


@contextmanager
def maintenance(db, operation):
    root = db.config.root
    with open(root / "runtime/instance.lock", "a") as instance:
        try:
            fcntl.flock(instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("请先停止应用；备份/恢复需离线维护，不能与运行实例并行")
        require(not db.gate.intent.exists(), "MAINTENANCE", "上次维护尚未处理，请检查journal", 423)
        atomic_json(db.gate.intent, {"operation": operation})
        with open(root / "runtime/write.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                db.gate.intent.unlink(missing_ok=True)


def encode(v):
    if isinstance(v, (date, datetime)):
        return {"$date": v.isoformat()}
    return v


def backup(db, target):
    models()
    journal = db.config.root / "runtime/backup-journal.json"
    with maintenance(db, "backup"):
        atomic_json(journal, {"phase": "collecting"})
        files = {}
        counts = {}
        tables = {}
        with db.engine.connect() as c:
            schema = c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            for name, t in metadata.tables.items():
                rows = [
                    {k: encode(v) for k, v in r.items()} for r in c.execute(select(t)).mappings()
                ]
                if name == "provider_configs":
                    for r in rows:
                        r["secret_ref"] = None
                tables[name] = rows
                counts[name] = len(rows)
            from app.modules.assets.schema import assets

            for a in c.execute(select(assets).where(assets.c.state == "ready")).mappings():
                b = (db.asset_root / a["storage_key"]).read_bytes()
                require(sha(b) == a["sha256"], "FILE_CORRUPT", "原附件hash不符", 422)
                files["assets/" + a["storage_key"]] = b
        files["database.json"] = json.dumps(
            tables, ensure_ascii=False, separators=(",", ":")
        ).encode()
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
                "app_version": "0.1.0",
                "created_at": iso(now()),
                "counts": counts,
                "restore_encoding": "typed-json-v1",
            },
        )
        atomic_json(journal, {"phase": "completed", "sha256": sha(target.read_bytes())})
    return target


def restore(db, source, confirm):
    require(confirm, "CONFIRM_REQUIRED", "恢复需明确指定 --replace-existing", 422)
    models()
    files = unpack(source)
    m = verify(files, "gulunote-backup")
    tables = json.loads(files["database.json"])
    require(set(tables) == set(metadata.tables), "INVALID_BACKUP", "表登记不一致，拒绝恢复", 422)
    with db.engine.connect() as c:
        current = c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    require(m["schema_revision"] == current, "SCHEMA_MISMATCH", "本版本仅恢复相同迁移版本备份", 422)
    generation = uid()
    schema = "gulunote_restore_" + generation.replace("-", "")
    asset_key = "stores/" + generation + "/attachments"
    target = db.config.root / asset_key
    url = make_url(db.config.db_url)
    admin = create_engine(url.set(database=None))
    newurl = url.set(database=schema)
    journal = db.config.root / "runtime/restore-journal.json"
    old = db.gate.read_active()
    with maintenance(db, "restore"):
        atomic_json(journal, {"phase": "preparing", "old": old, "schema": schema})
        with admin.begin() as c:
            c.exec_driver_sql(
                "CREATE DATABASE `" + schema + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin"
            )
        temp_root = db.config.root / "staging" / generation
        temp_root.mkdir(parents=True)
        env = {
            **os.environ,
            "GULUNOTE_DB_URL": newurl.render_as_string(hide_password=False),
            "GULUNOTE_DATA_ROOT": str(temp_root),
        }
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            check=True,
            capture_output=True,
        )
        engine = create_engine(newurl)
        with engine.begin() as c:
            for name, t in metadata.tables.items():
                rows = []
                for row in tables[name]:
                    require(set(row) == set(t.c.keys()), "INVALID_BACKUP", "备份字段不匹配", 422)
                    parsed = {}
                    for k, v in row.items():
                        if isinstance(v, dict) and set(v) == {"$date"}:
                            v = (
                                datetime.fromisoformat(v["$date"])
                                if "T" in v["$date"]
                                else date.fromisoformat(v["$date"])
                            )
                        parsed[k] = v
                    rows.append(parsed)
                require(len(rows) == m["counts"][name], "INVALID_BACKUP", "表数量不一致", 422)
                if rows:
                    c.execute(t.insert(), rows)
            # Validate formal object relationships before activation.
            from app.modules.notes.schema import notes, versions
            from app.modules.catalog.schema import folders
            from app.modules.assets.schema import assets, uploads

            allfolders = {r["id"]: r for r in c.execute(select(folders)).mappings()}
            for f in allfolders.values():
                seen = set()
                node = f
                while node["parent_id"]:
                    require(
                        node["id"] not in seen and node["parent_id"] in allfolders,
                        "INVALID_BACKUP",
                        "目录成环或父级缺失",
                        422,
                    )
                    seen.add(node["id"])
                    node = allfolders[node["parent_id"]]
            allnotes = {r["id"]: r for r in c.execute(select(notes)).mappings()}
            from app.core.types import content_hash

            for n in allnotes.values():
                require(
                    n["folder_id"] in allfolders
                    and content_hash(n["title"], n["markdown"]) == n["content_hash"],
                    "INVALID_BACKUP",
                    "笔记归属或正文hash不一致",
                    422,
                )
            for v in c.execute(select(versions)).mappings():
                require(v["note_id"] in allnotes, "INVALID_BACKUP", "历史所属笔记缺失", 422)
            for a in c.execute(select(assets).where(assets.c.state == "ready")).mappings():
                key = "assets/" + a["storage_key"]
                require(
                    a["owner_note_id"] in allnotes
                    and key in files
                    and sha(files[key]) == a["sha256"],
                    "INVALID_BACKUP",
                    "附件缺失或归属无效",
                    422,
                )
                dest = target / a["storage_key"]
                require(
                    dest.resolve().is_relative_to(target.resolve()),
                    "INVALID_BACKUP",
                    "附件路径越界",
                    422,
                )
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(files[key])
            epoch = uid()
            c.execute(update(libraries).values(epoch=epoch))
            for t in [receipts, cursors, changes, tombstones]:
                c.execute(delete(t))
            c.execute(update(heads).values(last_change_seq=0))
            c.execute(
                update(jobs)
                .where(jobs.c.state.not_in(["succeeded", "failed", "cancelled"]))
                .values(state="needs_confirmation", lease_token=None)
            )
            c.execute(
                update(uploads).where(uploads.c.state != "finalized").values(state="cancelled")
            )
            from app.modules.ai.schema import providers, requests

            c.execute(update(providers).values(secret_ref=None))
            c.execute(
                update(requests)
                .where(requests.c.state.in_(["queued", "generating"]))
                .values(state="needs_confirmation")
            )
            from app.modules.transfer.schema import transfers

            c.execute(update(transfers).values(state="expired", result_key=None))
            lid = c.scalar(select(libraries.c.id))
        target.mkdir(parents=True, exist_ok=True)
        active = {
            "generation": generation,
            "db_schema": schema,
            "asset_root": asset_key,
            "library_id": lid,
            "epoch": epoch,
        }
        atomic_json(journal, {"phase": "validated", "old": old, "new": active})
        atomic_json(db.gate.active, active)
        try:
            fresh = Database(db.config)
            with fresh.engine.connect() as c:
                require(fresh.identity(c)["epoch"] == epoch, "RESTORE_FAILED", "新库核验失败")
        except Exception:
            atomic_json(db.gate.active, old)
            atomic_json(journal, {"phase": "rolled_back", "old": old})
            raise
        atomic_json(journal, {"phase": "completed", "old": old, "new": active})
    return active


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["backup", "restore"])
    p.add_argument("path", type=Path)
    p.add_argument("--replace-existing", action="store_true")
    a = p.parse_args()
    db = Database(Config.load())
    result = backup(db, a.path) if a.action == "backup" else restore(db, a.path, a.replace_existing)
    print(result)


if __name__ == "__main__":
    main()
