"""Offline maintenance backup/restore. SQL in an uploaded package is never executed."""
from app import __version__

from app.platform.processes import runtime_command

from contextlib import contextmanager
from datetime import datetime, date
from pathlib import Path
from uuid import UUID
import argparse
from app.platform import locks
import json
import os
import subprocess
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
    settings,
)
from app.infrastructure.runtime_gate import atomic_json, durable_write
from app.modules.transfer.archive import pack, unpack, verify, sha


def models():
    import importlib

    for module in ["catalog", "notes", "assets", "search", "tasks", "ai", "transfer"]:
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
            except BaseException:
                # Restore may already have switched the pointer. Startup must inspect
                # its durable journal before any API or worker can start writing.
                if operation != "restore":
                    db.gate.intent.unlink(missing_ok=True)
                raise
            else:
                db.gate.intent.unlink(missing_ok=True)


def recover_maintenance(config):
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
    require(operation == "restore", "MAINTENANCE", "未知维护状态，请检查journal", 423)
    journal = config.root / "runtime/restore-journal.json"
    record = json.loads(journal.read_text(encoding="utf-8")) if journal.exists() else {}
    if "old" in intent_data:
        if record.get("new", {}).get("generation") != intent_data.get("generation"):
            record = {"phase": "interrupted", "old": intent_data["old"]}
    completed = record.get("phase") == "completed"
    require("old" in record, "MAINTENANCE", "恢复journal缺少旧库指针", 423)
    target = record.get("new") if completed else record["old"]
    require(isinstance(target, dict), "MAINTENANCE", "恢复目标无效", 423)
    models()
    url = make_url(config.db_url)
    engine = create_engine(url.set(database=target.get("db_schema", url.database)))
    try:
        with engine.connect() as c:
            identity = c.execute(select(libraries)).mappings().one()
            require(
                not target.get("epoch") or identity["epoch"] == target["epoch"],
                "RESTORE_FAILED",
                "恢复目标身份不符",
                423,
            )
            from app.modules.notes.schema import notes
            from app.modules.assets.schema import assets
            from app.modules.catalog.schema import folders
            from app.core.types import content_hash

            fids = set(c.execute(select(folders.c.id)).scalars())
            for n in c.execute(select(notes)).mappings():
                require(
                    n["folder_id"] in fids
                    and content_hash(n["title"], n["markdown"]) == n["content_hash"],
                    "RESTORE_FAILED",
                    "恢复目标笔记校验失败",
                    423,
                )
            root = config.root / target.get("asset_root", "attachments")
            for a in c.execute(select(assets).where(assets.c.state == "ready")).mappings():
                file = (root / a["storage_key"]).resolve()
                require(
                    file.is_relative_to(root.resolve())
                    and file.is_file()
                    and sha(file.read_bytes()) == a["sha256"],
                    "RESTORE_FAILED",
                    "恢复目标附件校验失败",
                    423,
                )
    finally:
        engine.dispose()
    atomic_json(config.root / "runtime/active.json", target)
    atomic_json(
        journal,
        {
            **record,
            "phase": "completed" if completed else "rolled_back",
            "recovered_at": iso(now()),
        },
    )
    intent.unlink()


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
                if name in {"operation_receipts", "deletion_previews"}:
                    rows = []
                elif name == "jobs":
                    for row in rows:
                        row.update(lease_token=None, lease_until=None)
                elif name == "uploads":
                    for row in rows:
                        row["receive_token"] = None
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
                "app_version": __version__,
                "created_at": iso(now()),
                "counts": counts,
                "restore_encoding": "typed-json-v1",
            },
        )
        atomic_json(journal, {"phase": "completed", "sha256": sha(target.read_bytes())})
    return target


def restore(db, source, confirm):
    require(False, "MAINTENANCE", "Use verified offline preview and cutover", 423)
    require(confirm, "CONFIRM_REQUIRED", "恢复需明确指定 --replace-existing", 422)
    models()
    files = unpack(source)
    m = verify(files, "gulunote-backup")
    try:
        tables = json.loads(files["database.json"])
    except (KeyError, ValueError):
        require(False, "INVALID_BACKUP", "数据库快照缺失或无效", 422)
    from .backup_compat import upgrade_snapshot

    with db.engine.connect() as conn:
        target_revision = conn.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one()
    tables, m = upgrade_snapshot(tables, m, target_revision)
    require(
        isinstance(tables, dict) and set(tables) == set(metadata.tables),
        "INVALID_BACKUP",
        "表登记不一致，拒绝恢复",
        422,
    )
    from app.infrastructure.schema import CHAR

    for name, table in metadata.tables.items():
        require(isinstance(tables[name], list), "INVALID_BACKUP", "表数据必须是列表", 422)
        for row in tables[name]:
            require(
                isinstance(row, dict) and set(row) == set(table.c.keys()),
                "INVALID_BACKUP",
                "备份字段不匹配",
                422,
            )
            for column in table.c:
                value = row[column.name]
                if (
                    value is not None
                    and isinstance(column.type, CHAR)
                    and column.type.length == 36
                    and column.name != "writer_id"
                ):
                    try:
                        valid = str(UUID(value)) == value and UUID(value).version == 4
                    except (ValueError, TypeError, AttributeError):
                        valid = False
                    require(valid, "INVALID_BACKUP", "备份包含无效身份字段", 422)
    for asset in tables["assets"]:
        require(
            asset["storage_key"] == asset["id"] + "/original",
            "INVALID_BACKUP",
            "附件存储路径无效",
            422,
        )
    from .validation import validate_relationships

    require(
        isinstance(m.get("schema_revision"), str)
        and isinstance(m.get("counts"), dict)
        and set(m["counts"]) == set(tables)
        and all(
            type(count) is int and count == len(tables[name]) for name, count in m["counts"].items()
        ),
        "INVALID_BACKUP",
        "备份版本或数量清单无效",
        422,
    )
    try:
        validate_relationships(tables)
    except (TypeError, ValueError, KeyError, AttributeError):
        require(False, "INVALID_BACKUP", "备份数据类型或关联无效", 422)
    with db.engine.connect() as c:
        current = c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
        application_account = c.exec_driver_sql("SELECT CURRENT_USER()").scalar_one()
    require(m["schema_revision"] == current, "SCHEMA_MISMATCH", "本版本仅恢复相同迁移版本备份", 422)
    generation = uid()
    schema = "gulunote_restore_" + generation.replace("-", "")
    asset_key = "stores/" + generation + "/attachments"
    target = db.config.root / asset_key
    url = make_url(db.config.db_url)
    admin_url = make_url(os.getenv("GULUNOTE_RESTORE_DB_URL", db.config.db_url))
    require(
        admin_url.drivername == url.drivername
        and admin_url.host == url.host
        and admin_url.port == url.port,
        "INVALID_INPUT",
        "恢复账号必须连接相同的MySQL服务",
        422,
    )
    admin = create_engine(admin_url.set(database=None))
    newurl = url.set(database=schema)
    journal = db.config.root / "runtime/restore-journal.json"
    old = db.gate.read_active()
    with maintenance(db, "restore", {"old": old, "generation": generation}):
        atomic_json(journal, {"phase": "preparing", "old": old, "schema": schema})
        with admin.begin() as c:
            c.exec_driver_sql(
                "CREATE DATABASE `" + schema + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin"
            )
            if application_account != c.exec_driver_sql("SELECT CURRENT_USER()").scalar_one():
                account, host = application_account.rsplit("@", 1)
                c.exec_driver_sql(
                    "GRANT ALL PRIVILEGES ON `" + schema + "`.* TO %s@%s", (account, host)
                )
        temp_root = db.config.root / "staging" / generation
        temp_root.mkdir(parents=True)
        env = {
            **os.environ,
            "GULUNOTE_DB_URL": newurl.render_as_string(hide_password=False),
            "GULUNOTE_DATA_ROOT": str(temp_root),
        }
        subprocess.run(
            runtime_command("alembic", "upgrade", "head"),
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
            from app.modules.catalog.schema import closure, sections

            library = c.execute(select(libraries)).mappings().one()
            for name, table in metadata.tables.items():
                if "library_id" in table.c:
                    require(
                        not c.scalar(
                            select(table.c.library_id)
                            .where(table.c.library_id != library["id"])
                            .limit(1)
                        ),
                        "INVALID_BACKUP",
                        "备份包含其他知识库的数据",
                        422,
                    )
            roots = {r["root_folder_id"]: r for r in c.execute(select(sections)).mappings()}
            require(
                {r["code"] for r in roots.values()} == {"work", "study", "life", "inbox"}
                and len(roots) == 4,
                "INVALID_BACKUP",
                "系统分区不完整",
                422,
            )
            expected_closure = set()
            for f in allfolders.values():
                require(
                    (
                        f["is_root"]
                        and f["id"] in roots
                        and f["parent_id"] is None
                        and f["section_id"] == roots[f["id"]]["id"]
                    )
                    or (not f["is_root"] and f["parent_id"] in allfolders),
                    "INVALID_BACKUP",
                    "目录根或父级无效",
                    422,
                )
                seen = set()
                node = f
                depth = 0
                expected_closure.add((f["id"], f["id"], 0))
                while node["parent_id"]:
                    require(
                        node["id"] not in seen and node["parent_id"] in allfolders,
                        "INVALID_BACKUP",
                        "目录成环或父级缺失",
                        422,
                    )
                    seen.add(node["id"])
                    node = allfolders[node["parent_id"]]
                    depth += 1
                    require(
                        node["section_id"] == f["section_id"],
                        "INVALID_BACKUP",
                        "目录分区不一致",
                        422,
                    )
                    expected_closure.add((node["id"], f["id"], depth))
            require(
                set(
                    c.execute(
                        select(closure.c.ancestor_id, closure.c.descendant_id, closure.c.depth)
                    ).all()
                )
                == expected_closure,
                "INVALID_BACKUP",
                "目录闭包与父级关系不一致",
                422,
            )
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
                durable_write(dest, files[key])
            source_epoch = c.scalar(select(libraries.c.epoch))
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
                update(jobs)
                .where(
                    jobs.c.epoch == source_epoch,
                    jobs.c.state == "needs_confirmation",
                    jobs.c.type.in_(["delete", "asset_delete", "thumbnail", "history_prune"]),
                )
                .values(
                    epoch=epoch,
                    state="pending",
                    attempt=0,
                    lease_token=None,
                    lease_until=None,
                    run_after=now(),
                    cancel_requested=False,
                )
            )
            c.execute(
                update(uploads).where(uploads.c.state != "finalized").values(state="cancelled")
            )
            # Thumbnails are local caches, not portable backup contents. A
            # completed source job cannot prove that this machine has its PNG.
            from app.infrastructure.uow import Tx
            from app.worker.queue import enqueue

            library = c.execute(select(libraries)).mappings().one()
            head = c.execute(select(heads).where(heads.c.library_id == library["id"])).mappings().one()
            tx = Tx(c, library, head)
            for aid in c.scalars(select(assets.c.id).where(
                assets.c.state == "ready", assets.c.thumbnail_status.in_(["pending", "ready"]),
            )).all():
                c.execute(update(assets).where(assets.c.id == aid).values(thumbnail_status="pending"))
                enqueue(tx, "thumbnail", {"asset_id": aid}, "thumbnail:" + aid)
            from app.modules.ai.schema import providers, requests, rules

            c.execute(update(providers).values(secret_ref=None))
            c.execute(update(rules).values(enabled=False, revision=rules.c.revision + 1))
            c.execute(
                update(settings)
                .where(settings.c.key == "trash_retention_days")
                .values(value_json=0, revision=settings.c.revision + 1)
            )
            c.execute(
                update(requests)
                .where(requests.c.state.in_(["queued", "generating"]))
                .values(state="needs_confirmation")
            )
            from app.modules.transfer.schema import transfers
            from app.modules.assets.schema import refs

            c.execute(update(transfers).values(state="expired", result_key=None))
            c.execute(delete(refs).where(refs.c.ref_kind == "export"))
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
            try:
                with fresh.engine.connect() as c:
                    require(fresh.identity(c)["epoch"] == epoch, "RESTORE_FAILED", "新库核验失败")
            finally:
                fresh.engine.dispose()
        except Exception:
            atomic_json(db.gate.active, old)
            atomic_json(journal, {"phase": "rolled_back", "old": old})
            raise
        atomic_json(journal, {"phase": "completed", "old": old, "new": active})
        engine.dispose()
        admin.dispose()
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
