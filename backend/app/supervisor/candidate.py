"""离线维护只写预分配的空 schema 和本次新建的原件根。"""

from contextlib import contextmanager
from pathlib import Path
import re

from alembic import command
from sqlalchemy import and_, create_engine, inspect, select
from app.core.types import digest
from app.desktop.roles import alembic_config
from app.infrastructure.schema import metadata
from app.infrastructure.runtime_gate import atomic_json
from app.platform.files import durable_write
from .inventory import HEAD, capture, columns, convert, decode, encode, inventory, schema, valid


@contextmanager
def isolated(db, name):
    valid(
        re.fullmatch(r"[A-Za-z0-9_]{1,64}", name)
        and name.lower() != db.engine.url.database.lower(),
        "Candidate overlaps live database",
    )
    if db.config.mode == "test":
        valid(
            name.startswith("gulunote_test_") and "test" in db.config.root.parts,
            "Unsafe test candidate",
        )
    engine = create_engine(
        db.engine.url.set(database=name), connect_args={"init_command": "SET time_zone='+00:00'"}
    )
    try:
        with engine.connect() as conn:
            valid(
                conn.exec_driver_sql("SELECT DATABASE()").scalar_one() == name,
                "Unexpected candidate database",
            )
        yield engine
    finally:
        engine.dispose()


def upgrade(engine, version):
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, version)
        valid(schema(conn) == version, "Unexpected migration head")


def quarantine(tables, epoch):
    from .inventory import strip_authority

    strip_authority(tables)
    lib = tables["libraries"][0]
    tables["library_history_epochs"].append({"library_id": lib["id"], "epoch": lib["epoch"]})
    lib["epoch"] = epoch
    head = tables["library_heads"][0]
    head.update(
        first_write_seq=None,
        last_change_seq=0,
        authorization_version=head["authorization_version"] + 1,
    )
    for name in ("operation_receipts", "deletion_previews", "client_note_cursors", "changes"):
        tables[name] = []
    for job in tables["jobs"]:
        job.update(lease_token=None, lease_until=None)
        if job["state"] not in {"succeeded", "failed", "cancelled"}:
            job.update(state="needs_confirmation", cancel_requested=True)
    for request in tables["ai_requests"]:
        if request["state"] in {"queued", "generating"}:
            request["state"] = "needs_confirmation"
    for provider in tables["provider_configs"]:
        provider["secret_ref"] = None
    for rule in tables["ai_automation_rules"]:
        if rule["enabled"]:
            rule.update(enabled=False, revision=rule["revision"] + 1)
    for setting in tables["app_settings"]:
        if setting["key"] == "trash_retention_days" and setting["value_json"]:
            setting.update(value_json=0, revision=setting["revision"] + 1)
    for upload in tables["uploads"]:
        upload["receive_token"] = None
        if upload["state"] != "finalized":
            upload["state"] = "cancelled"
    for transfer in tables["transfer_requests"]:
        transfer.update(state="expired", result_key=None)
        if transfer["kind"] == "import":
            transfer["payload_json"].pop("token", None)
    tables["asset_refs"] = [r for r in tables["asset_refs"] if r["ref_kind"] != "export"]
    for asset in tables["assets"]:
        if asset["state"] == "ready" and asset["thumbnail_status"] == "ready":
            asset["thumbnail_status"] = "pending"


def collection_hits(conn, data, at):
    from app.modules.ai.collections import query

    return {
        r["id"]: list(conn.scalars(query(conn, r["library_id"], r["filters_json"], at=at)))
        for r in data["knowledge_collections"]
    }


def rebuild(conn, data):
    from app.modules.search.service import index
    from types import SimpleNamespace

    tx = SimpleNamespace(conn=conn, lid=data["libraries"][0]["id"])
    for row in data["notes"]:
        index(tx, row)
    for name in ("search_documents", "search_blocks"):
        table = metadata.tables[name]
        data[name] = [
            {k: encode(v) for k, v in r.items()} for r in conn.execute(select(table)).mappings()
        ]


def primary_key(table, row):
    # 日记复合主键的 day_key 在包内为 {"$date": ...}。排序、哈希与 SQL 条件均用列的原生类型。
    raw = {c.name: row[c.name] for c in table.primary_key}
    typed = decode(table, raw)
    return tuple(typed[k] for k in raw)


def load(engine, snapshot, root: Path, checkpoints: Path, *, resume=False, program=None):
    revision, tables, files = snapshot
    if not resume:
        valid(not inspect(engine).get_table_names(), "Candidate must be empty")
        root.mkdir(mode=0o700, parents=True)
        checkpoints.mkdir(mode=0o700, parents=True)
        if program:
            program.create(engine, revision, checkpoints.parent)
        else:
            upgrade(engine, revision)
        atomic_json(checkpoints / "ready.json", {"revision": revision})
    valid(
        checkpoints.resolve() == checkpoints
        and (checkpoints / "ready.json").is_file()
        and not (checkpoints / "transforming.json").exists(),
        "Allocate a fresh candidate",
    )
    valid(root.resolve() == root and root.is_dir(), "Unsafe candidate root")
    with engine.connect() as conn:
        valid(schema(conn) == revision, "Uncertain DDL, allocate a new candidate")
    for name, rows in tables.items():
        table = metadata.tables[name]
        keys = [c.name for c in table.primary_key]
        ordered = sorted(rows, key=lambda row: primary_key(table, row))
        for offset in range(0, len(rows), 500):
            batch = ordered[offset : offset + 500]
            path = checkpoints / f"{name}-{offset}.json"
            expected = dict(
                revision=revision,
                table=name,
                start=[batch[0][k] for k in keys],
                end=[batch[-1][k] for k in keys],
                count=len(batch),
                source=digest(batch),
            )
            with engine.begin() as conn:
                query = select(*columns(revision)[name]).order_by(*table.primary_key).offset(offset)
                if not path.exists() and not (resume and conn.execute(query.limit(1)).first()):
                    conn.execute(table.insert(), [decode(table, row) for row in batch])
                read = conn.execute(query.limit(len(batch))).mappings()
                actual = [{k: encode(v) for k, v in row.items()} for row in read]
                valid(batch == actual, "Batch mismatch: " + name)
                expected["result"] = digest(actual)
            if path.exists():
                import json

                valid(json.loads(path.read_text()) == expected, "Checkpoint changed")
            else:
                atomic_json(path, expected)
    for name, content in files.items():
        dest = root / name.removeprefix("assets/")
        valid(dest.resolve() == dest and dest.is_relative_to(root), "Unsafe original path")
        if dest.exists():
            valid(resume and dest.read_bytes() == content, "Unexpected original")
        else:
            durable_write(dest, content)
    with engine.connect() as conn:
        _, actual, originals = capture(conn, root)
        valid(inventory(actual, originals) == inventory(tables, files), "Trial readback mismatch")


def build(db, snapshot, target, directory, *, at, resume=False):
    revision, source, files = snapshot
    root = db.config.root / target["asset_root"]
    valid(
        not root.is_relative_to(db.asset_root)
        and not db.asset_root.is_relative_to(root)
        and root.resolve() == root,
        "Overlapping originals",
    )
    with isolated(db, target["db_schema"]) as engine:
        load(engine, snapshot, root, directory / "candidate", resume=resume)
        with engine.connect() as conn:
            expected_hits = collection_hits(conn, source, at)
        # 进入结构变换后禁止按旧检查点原地重试。
        atomic_json(directory / "candidate/transforming.json", {"target": HEAD})
        if revision != HEAD:
            upgrade(engine, HEAD)
        data = convert(revision, source)
        quarantine(data, target["epoch"])
        data["search_documents"] = []
        data["search_blocks"] = []
        with engine.begin() as conn:
            _, before, originals = capture(conn, root)
            for name, rows in source.items():
                old = [
                    {col.name: row[col.name] for col in columns(revision)[name]}
                    for row in before[name]
                ]
                valid(
                    inventory({name: old}, {}) == inventory({name: rows}, {}),
                    "Unexpected DDL changes: " + name,
                )
            apply_changes(conn, before, data)
            rebuild(conn, data)
            _, actual, originals = capture(conn, root)
            result = inventory(actual, originals)
            valid(inventory(data, files) == result, "Candidate readback mismatch")
            target["watermark"] = data["library_heads"][0]["write_seq"]
            target["asset_device"] = str(root.stat().st_dev)
            target["server_uuid"] = conn.exec_driver_sql("SELECT @@server_uuid").scalar_one()
            hits = collection_hits(conn, data, at)
            valid(hits == expected_hits, "Collection membership changed")
            return result, hits


def apply_changes(conn, before, after):
    # 只更新差异，避免重写正文、原件引用和业务历史。
    for name, rows in before.items():
        table = metadata.tables[name]

        def keyed(items):
            return {primary_key(table, r): r for r in items}

        old, new = keyed(rows), keyed(after[name])
        for key, row in old.items():
            if new.get(key) == row:
                continue
            where = and_(*(c == value for c, value in zip(table.primary_key, key)))
            if key not in new:
                conn.execute(table.delete().where(where))
            else:
                changes = {k: v for k, v in new[key].items() if v != row[k]}
                conn.execute(table.update().where(where).values(**decode(table, changes)))
        for key in new.keys() - old.keys():
            conn.execute(table.insert().values(**decode(table, new[key])))
