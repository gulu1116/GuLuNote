"""Clone a stopped, locally owned schema before applying a new package migration."""

import json
import os
import re
import shutil
from uuid import uuid4

from sqlalchemy.engine import make_url

from app.infrastructure.runtime_gate import atomic_json
from app.platform.processes import runtime_command
from app.platform import locks


def recover(config):
    journal = config.root / "runtime/upgrade-journal.json"
    if not journal.exists():
        return
    record = json.loads(journal.read_text(encoding="utf-8"))
    if record.get("phase") not in {"completed", "rolled_back"}:
        atomic_json(config.library / "runtime/active.json", record["old_active"])
        config.values["active_version"] = record["old_version"]
        config.save()
        atomic_json(journal, {**record, "phase": "rolled_back"})


def confirm(config):
    journal = config.root / "runtime/upgrade-journal.json"
    if journal.exists():
        record = json.loads(journal.read_text(encoding="utf-8"))
        if record.get("phase") == "switched" and record["new_version"] == config.values["active_version"]:
            atomic_json(journal, {**record, "phase": "completed"})


def rollback(config):
    """Select the retained old schema only while both process owners are absent."""
    with (config.root / "runtime/launcher.lock").open("a") as owner, (config.library / "runtime/instance.lock").open("a") as instance:
        try:
            locks.flock(owner, locks.LOCK_EX | locks.LOCK_NB)
            locks.flock(instance, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("请先退出 GuLuNote，再回退到旧版本") from None
        journal = config.root / "runtime/upgrade-journal.json"
        if not journal.exists():
            raise RuntimeError("没有可用的升级回退记录，未改变当前知识库")
        record = json.loads(journal.read_text(encoding="utf-8"))
        atomic_json(config.library / "runtime/active.json", record["old_active"])
        config.values["active_version"] = record["old_version"]
        config.save()
        atomic_json(journal, {**record, "phase": "rolled_back"})
        return {"version": record["old_version"], "state": "rolled_back"}


def upgrade(config, mysql, manifest, env):
    active_path = config.library / "runtime/active.json"
    old_active = json.loads(active_path.read_text(encoding="utf-8")) if active_path.exists() else {}
    old_schema = old_active.get("db_schema", config.values["mysql_schema"])
    if not re.fullmatch(r"gulunote(?:_restore_[a-f0-9]+)?", old_schema):
        raise ValueError("Unexpected active schema; upgrade refused")
    with mysql.connect(database=old_schema) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        revision = cursor.fetchone()[0]
    if revision == manifest["schema_revision"]:
        atomic_json(config.root / "runtime/upgrade-journal.json", dict(
            phase="switched", old_version=config.values["active_version"],
            new_version=manifest["version"], old_active=old_active, new_active=old_active,
        ))
        return  # No database migration; existing settings and browser origin persist.
    identity = uuid4().hex
    schema = "gulunote_restore_" + identity
    candidate = config.library / "staging" / ("upgrade-" + identity)
    candidate.mkdir(parents=True)
    old_assets = config.library / old_active.get("asset_root", "attachments")
    asset_key = f"stores/{identity}/attachments"
    assets = config.library / asset_key
    required = sum(p.stat().st_size for p in old_assets.rglob("*") if p.is_file())
    if shutil.disk_usage(config.root).free < required * 2 + 1024**3:
        raise RuntimeError("升级所需空间不足，原程序与知识库已保留")
    journal = config.root / "runtime/upgrade-journal.json"
    record = dict(
        phase="preparing", installation_id=config.values["installation_id"],
        old_version=config.values["active_version"], new_version=manifest["version"],
        old_active=old_active, old_schema=old_schema, candidate_schema=schema,
    )
    atomic_json(journal, record)
    try:
        # The original schema is an exact internal rollback snapshot, including
        # credentials references, rules and IDs. Portable restore reset rules
        # are intentionally not applied to this local upgrade path.
        with mysql.connect(database=old_schema) as connection, connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
            cursor.execute("SHOW TABLES")
            tables = [row[0] for row in cursor.fetchall()]
            for name in tables:
                if not re.fullmatch(r"[a-z0-9_]+", name):
                    raise ValueError("Unexpected table name")
                cursor.execute(f"CREATE TABLE `{schema}`.`{name}` LIKE `{old_schema}`.`{name}`")
                cursor.execute(f"INSERT INTO `{schema}`.`{name}` SELECT * FROM `{old_schema}`.`{name}`")
                cursor.execute(f"SELECT (SELECT COUNT(*) FROM `{schema}`.`{name}`) = (SELECT COUNT(*) FROM `{old_schema}`.`{name}`)")
                if cursor.fetchone()[0] != 1:
                    raise RuntimeError("升级快照记录数校验失败")
        shutil.copytree(old_assets, assets)
        for source in old_assets.rglob("*"):
            if source.is_file():
                import hashlib

                target = assets / source.relative_to(old_assets)
                with source.open("rb") as a, target.open("rb") as b:
                    if hashlib.file_digest(a, "sha256").digest() != hashlib.file_digest(b, "sha256").digest():
                        raise RuntimeError("升级快照附件校验失败")
        url = make_url(env["GULUNOTE_DB_URL"]).set(database=schema)
        migration_env = {**env, "GULUNOTE_DB_URL": url.render_as_string(hide_password=False), "GULUNOTE_DATA_ROOT": str(candidate)}
        result = mysql.processes.run(runtime_command("migrate"), env=migration_env, capture_output=True, timeout=300,
                                creationflags=0x08000000 if os.name == "nt" else 0)
        if result.returncode:
            (config.root / "logs/upgrade-failure.log").write_bytes(result.stderr[-64000:])
            raise RuntimeError("候选库迁移失败，原知识库未改变")
        new_active = {**old_active, "db_schema": schema, "asset_root": asset_key, "generation": identity}
        atomic_json(active_path, new_active)
        config.values["active_version"] = manifest["version"]
        config.save()
        atomic_json(journal, {**record, "phase": "switched", "new_active": new_active})
    except BaseException:
        atomic_json(active_path, old_active)
        atomic_json(journal, {**record, "phase": "rolled_back"})
        raise
