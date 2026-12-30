"""离线维护只写预分配的空 schema 和本次新建的原件根。"""

from contextlib import contextmanager
from itertools import batched, chain, groupby
from pathlib import Path
import re

from sqlalchemy import create_engine, inspect, select, tuple_
from app.core.types import canonical, digest
from app.infrastructure.schema import metadata
from app.modules.ai import ACTIVE_REQUESTS
from app.infrastructure.runtime_gate import atomic_json
from app.platform.files import durable_write
from .migrations import upgrade
from .inventory import (
    HEAD, capture, checked_columns, columns, convert, decode, inventory, readback, snapshot_rows,
    strip_authority,
)
from .validation import valid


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


def quarantine(source, epoch):
    """Prepare a new epoch without copying unchanged notes, versions or event payloads."""
    tables = source.copy()
    strip_authority(tables)  # Already detached jobs and uploads.

    def editable(name):
        tables[name] = [row.copy() for row in tables[name]]
        return tables[name]

    lib = editable("libraries")[0]
    tables["library_history_epochs"] = [
        *tables["library_history_epochs"], {"library_id": lib["id"], "epoch": lib["epoch"]},
    ]
    lib["epoch"] = epoch
    head = editable("library_heads")[0]
    head.update(
        first_write_seq=None,
        last_change_seq=0,
        authorization_version=head["authorization_version"] + 1,
    )
    tables["client_note_cursors"] = []
    tables["changes"] = []
    for job in tables["jobs"]:
        if job["state"] not in {"succeeded", "failed", "cancelled"}:
            job.update(state="needs_confirmation", cancel_requested=True)
    for request in editable("ai_requests"):
        if request["state"] in ACTIVE_REQUESTS:
            request["state"] = "needs_confirmation"
    for rule in editable("ai_automation_rules"):
        if rule["enabled"]:
            rule.update(enabled=False, revision=rule["revision"] + 1)
    for setting in editable("app_settings"):
        if setting["key"] == "trash_retention_days" and setting["value_json"]:
            setting.update(value_json=0, revision=setting["revision"] + 1)
    for upload in tables["uploads"]:
        if upload["state"] != "finalized":
            upload["state"] = "cancelled"
    for transfer in editable("transfer_requests"):
        transfer.update(state="expired", result_key=None)
    tables["asset_refs"] = [r for r in tables["asset_refs"] if r["ref_kind"] != "export"]
    for asset in editable("assets"):
        if asset["state"] == "ready" and asset["thumbnail_status"] == "ready":
            asset["thumbnail_status"] = "pending"
    return tables


def collection_hits(conn, data, at):
    from app.modules.ai.collections import member_ids

    # Membership is read-only and the relative-day boundary is fixed for this one snapshot.
    by_filter, hits = {}, {}
    for row in data["knowledge_collections"]:
        lid, filters = row["library_id"], row["filters_json"]
        key = lid, canonical(filters)
        if key not in by_filter:
            by_filter[key] = list(member_ids(conn, lid, filters, at=at))
        hits[row["id"]] = by_filter[key]
    return hits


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
        actual_revision, fields = checked_columns(conn)
        valid(actual_revision == revision, "Uncertain DDL, allocate a new candidate")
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
                query = select(*fields[name]).order_by(*table.primary_key).offset(offset)
                if not path.exists() and not (resume and conn.execute(query.limit(1)).first()):
                    conn.execute(table.insert(), [decode(table, row) for row in batch])
                actual = snapshot_rows(conn, query.limit(len(batch)))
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
        valid(readback(conn, root) == inventory(tables, files), "Trial readback mismatch")


def build(db, snapshot, target, directory, *, at, resume=False):
    from app.modules.search.indexing import document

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
        data = quarantine(convert(revision, source), target["epoch"])
        # Recompute live search rows before the diff. Carry legacy blocks through unchanged.
        lid = data["libraries"][0]["id"]
        data["search_documents"] = [document(lid, row) for row in data["notes"]]
        with engine.begin() as conn:
            before = capture(conn, root, retain_files=False)[1]
            fields = columns(revision) if revision != HEAD else None
            for name, rows in source.items():
                old = before[name]
                if fields is not None:
                    keys = [col.name for col in fields[name]]
                    old = [{k: row[k] for k in keys} for row in old]
                valid(
                    inventory({name: old}, {}) == inventory({name: rows}, {}),
                    "Unexpected DDL changes: " + name,
                )
            apply_changes(conn, before, data)
            del before
            result = readback(conn, root)
            valid(inventory(data, files) == result, "Candidate readback mismatch")
            target["watermark"] = data["library_heads"][0]["write_seq"]
            target["asset_device"] = str(root.stat().st_dev)
            target["server_uuid"] = conn.exec_driver_sql("SELECT @@server_uuid").scalar_one()
            hits = collection_hits(conn, data, at)
            valid(hits == expected_hits, "Collection membership changed")
            return result, hits


def _edits(table, rows, pending):
    for row in rows:
        key = primary_key(table, row)
        target = pending.pop(key, None)
        if target != row:
            yield key, None if target is None else {k: v for k, v in target.items() if v != row[k]}


def apply_changes(conn, before, after):
    # Only apply the diff. An empty target must never remove rows outside the snapshot.
    for name, rows in before.items():
        if rows == after[name]:
            continue
        table = metadata.tables[name]
        pending = {primary_key(table, r): r for r in after[name]}
        # Preserve edit order. JSON true and 1 compare equal in Python but are distinct writes.
        for _, edits in groupby(_edits(table, rows, pending), key=lambda edit: canonical(edit[1])):
            first, values = next(edits)
            stmt = table.delete() if values is None else table.update().values(**decode(table, values))
            keys = chain((first,), (key for key, _ in edits))
            for batch in batched(keys, 256):
                conn.execute(stmt.where(tuple_(*table.primary_key).in_(batch)))
        for batch in batched(pending.values(), 500):
            conn.execute(table.insert(), [decode(table, row) for row in batch])
