"""按主键核对快照。清单只保存标识和摘要，业务值留在保全包。"""

from datetime import date, datetime
import json
from uuid import UUID

from sqlalchemy import Date, DateTime, select
from app.core.types import canonical, digest
from app.platform.files import FileFingerprint, stream_fingerprint
from app.modules.assets.originals import original_key, original_path
from app.infrastructure.schema import CHAR, alembic_version, metadata, row_dicts
from app.modules.transfer.archive import sha, unpack, verify
from .backup_compat import upgrade_snapshot, REVISIONS, ACTION_FIELDS, ACTION_TABLES, PROJECT_TABLES, WORKSPACE_TABLES, TOOLS_TABLES
from .validation import valid, validate_history, validate_relationships, validate_tree

EVENTS = "0020_event_history"
RECOVERY = "0018_note_recovery"
HEAD = REVISIONS[-1]
OLD = "0016_knowledge"
SAFETY = "0017_library_safety"
ADDED = {
    "library_heads": {"write_seq", "first_write_seq", "authorization_version"},
    "operation_receipts": {"route", "local_only"},
}


def encode(value):
    if isinstance(value, (date, datetime)):
        return {"$date": value.isoformat()}
    return value


def decode(table, row):
    parsed = dict(row)
    for name, value in row.items():
        column = table.c[name]
        if value is None:
            valid(column.nullable, "Unexpected null")
        elif isinstance(column.type, (Date, DateTime)):
            valid(isinstance(value, dict) and set(value) == {"$date"}, "Invalid date")
            cls = datetime if isinstance(column.type, DateTime) else date
            parsed[name] = cls.fromisoformat(value["$date"])
            valid(encode(parsed[name]) == value, "Invalid date precision")
        elif isinstance(column.type, CHAR) and column.type.length == 36 and name != "writer_id":
            # 设备隔离的草稿占用使用 UUIDv5，旧 writer 占用仍为 UUIDv4。
            draft = table.name == "asset_refs" and name == "ref_owner_id" and row.get("ref_kind") == "draft"
            try:
                parsed_id = UUID(value)
            except (ValueError, AttributeError, TypeError):
                valid(False, "Invalid UUID")
            valid(str(parsed_id) == value and parsed_id.version in ((4, 5) if draft else (4,)),
                  "Invalid UUID")
    return parsed


def columns(revision):
    valid(revision in REVISIONS[REVISIONS.index(OLD):], "Unsupported database revision")
    omitted = {"note_batches", "note_batch_items"} if revision in (OLD, SAFETY) else set()
    fields = {"note_versions": {"kind"}} if revision in (OLD, SAFETY) else {}
    index = REVISIONS.index(revision)
    if index < REVISIONS.index(EVENTS):
        fields["business_events"] = {"timezone", "occurred_at"}
    if revision in (OLD, SAFETY, RECOVERY):
        fields.update(notes={"note_type", "remark", "next_step"}, tasks={"remark", "next_step"})
    if index < REVISIONS.index("0024_tools"):
        omitted.update(TOOLS_TABLES)
    if index < REVISIONS.index("0023_workspace"):
        omitted.update(WORKSPACE_TABLES)
    if index < REVISIONS.index("0022_projects"):
        omitted.update(PROJECT_TABLES)
        fields.setdefault("tasks", set()).add("promoted_project_id")
    if index < REVISIONS.index("0021_actions"):
        omitted.update(ACTION_TABLES)
        for name, added in ACTION_FIELDS.items():
            fields.setdefault(name, set()).update(added)
    if revision == OLD:
        omitted.update({"business_events", "library_history_epochs"})
        fields.update(ADDED)
    return {
        name: [col for col in t.c if col.name not in fields.get(name, ())]
        for name, t in metadata.tables.items()
        if name not in omitted
    }


def schema(conn):
    return checked_columns(conn)[0]


def checked_columns(conn):
    revision = conn.execute(alembic_version.select()).scalar_one()
    fields = columns(revision)
    actual = {}
    # Inspect the live database on every verification, excluding views like SHOW FULL TABLES.
    for name, column in conn.exec_driver_sql(
        "SELECT c.TABLE_NAME, c.COLUMN_NAME FROM information_schema.COLUMNS c "
        "JOIN information_schema.TABLES t USING (TABLE_SCHEMA, TABLE_NAME) "
        "WHERE c.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE'"
    ):
        actual.setdefault(name, set()).add(column)
    valid(actual.keys() == set(fields) | {"alembic_version"}, "Unknown tables")
    for name, cols in fields.items():
        valid(actual[name] == {c.name for c in cols}, "Column mismatch: " + name)
    return revision, fields


def snapshot_rows(conn, query):
    """Keep a single typed copy of each table or checkpoint batch."""
    with conn.execute(query.execution_options(yield_per=128)) as rows:
        return list(row_dicts(rows, encode=encode))


def capture_active(conn, db, *, retain_files=True):
    snapshot = capture(conn, db.asset_root, retain_files=retain_files)
    # check() already requires exactly one library in this same repeatable-read snapshot.
    db.verify_identity(conn, snapshot[1]["libraries"][0])
    return snapshot


def capture(conn, root, *, retain_files=True):
    """Check every original. Keep only its fingerprint when no bytes will be published."""
    revision, fields = checked_columns(conn)
    tables = {}
    for name, cols in fields.items():
        data = select(*cols).order_by(*metadata.tables[name].primary_key)
        tables[name] = snapshot_rows(conn, data)
    originals, files = {}, {}
    for a in tables["assets"]:
        if a["state"] == "ready":
            path = original_path(root, a)
            valid(path, "Missing or unsafe original")
            key = "assets/" + a["storage_key"]
            if retain_files:
                files[key] = content = path.read_bytes()
                originals[key] = len(content), sha(content)
            else:
                with path.open("rb") as stream:
                    originals[key] = stream_fingerprint(stream, size_hint=a["bytes"])
    check(tables, originals, revision, fields)
    return revision, tables, files if retain_files else originals


def check(tables, originals, revision, fields):
    valid(set(tables) == set(fields), "Table mismatch")
    for name, cols in fields.items():
        valid(isinstance(tables[name], list), "Invalid rows: " + name)
        keys = {c.name for c in cols}
        for row in tables[name]:
            valid(isinstance(row, dict) and set(row) == keys, "Field mismatch: " + name)
            decode(metadata.tables[name], row)
    valid(len(tables["libraries"]) == len(tables["library_heads"]) == 1, "Expected one library")
    lid = tables["libraries"][0]["id"]
    valid(
        all(row.get("library_id", lid) == lid for rows in tables.values() for row in rows),
        "Mixed libraries",
    )
    # Validate legacy relationships against a converted copy, retaining the source shape.
    validate_relationships(_upgrade(revision, tables) if revision != HEAD else tables)
    validate_tree(tables)
    validate_history(tables)
    owners = {n["id"] for n in tables["notes"]}
    expected = set()
    for asset in tables["assets"]:
        valid(asset["storage_key"] == original_key(asset["id"]), "Unsafe storage key")
        if asset["state"] == "ready":
            key = "assets/" + asset["storage_key"]
            valid(
                (asset["owner_note_id"] in owners or bool(asset.get("capture_id")))
                and originals.get(key) == (asset["bytes"], asset["sha256"]),
                "Original file mismatch",
            )
            expected.add(key)
    valid(originals.keys() == expected, "Undeclared originals")


def job_export(value):
    if isinstance(value, dict):
        return {k: job_export(v) for k, v in value.items()
                if not k.endswith(("_token", "_secret", "_credential")) and k not in {
                    "token", "feature_version", "secret_ref", "api_key", "authorization_version",
                    "authorization", "cookie", "password", "confirmation", "execution_grant",
                    "tool_session", "apply_origin", "frozen",
                }}
    if isinstance(value, list):
        return [job_export(item) for item in value]
    return value


def strip_authority(tables):
    """Replace affected tables without mutating the source snapshot's rows."""
    if "app_settings" in tables:
        tables["app_settings"] = [
            row for row in tables["app_settings"] if not row["key"].startswith("rule_scope_")
        ]
    tables["provider_configs"] = [dict(r, secret_ref=None) for r in tables["provider_configs"]]
    # Drop the old list before projecting rows so package reads retain at most one extra job.
    jobs = tables["jobs"] = tables["jobs"].copy()
    for i, row in enumerate(jobs):
        jobs[i] = dict(row, lease_token=None, lease_until=None,
                       payload_json=job_export(row["payload_json"]), result_json=job_export(row["result_json"]))
    tables["transfer_requests"] = [
        dict(r, payload_json={k: v for k, v in r["payload_json"].items() if k != "token"})
        if r["kind"] == "import" else r for r in tables["transfer_requests"]
    ]
    tables["uploads"] = [dict(r, receive_token=None) for r in tables["uploads"]]
    # 回执和预览可包含令牌。换代均失效，不导出可执行授权。
    if "note_batches" in tables:
        tables["note_batches"] = []
        tables["note_batch_items"] = []
    tables["operation_receipts"] = []
    tables["deletion_previews"] = []


def read_package(path, *, retain_files=True):
    def fingerprint(name):
        return name == "database.sql" or (not retain_files and name.startswith("assets/"))

    files = unpack(path, fingerprint=fingerprint)
    manifest = verify(files, "gulunote-backup")
    try:
        valid(manifest["restore_encoding"] == "typed-json-v1", "Unknown encoding")
        files.pop("database.sql")
        files.pop("manifest.json")
        data = json.loads(files.pop("database.json"))
        valid(
            manifest["schema_revision"] in REVISIONS
            and manifest["counts"] == {k: len(v) for k, v in data.items()},
            "Version or count mismatch",
        )
        revision = manifest["schema_revision"]
        valid(
            isinstance(manifest["app_version"], str)
            and (revision != OLD or manifest["app_version"] == "0.4.1"),
            "Unverified source version",
        )
        valid(
            all(type(value) is int for value in manifest["counts"].values()), "Invalid table count"
        )
        if revision not in REVISIONS[REVISIONS.index(OLD):]:
            data, manifest = upgrade_snapshot(data, manifest, OLD)
            revision = OLD
        # verify() has already checked the size and digest of these exact bytes.
        originals = {
            entry["path"]: FileFingerprint(entry["bytes"], entry["sha256"])
            for entry in manifest["files"] if entry["path"] in files
        }
        check(data, originals, revision, columns(revision))
        for name, rows in sorted(data.items()):
            _key_rows(name, rows, _check_encoding)
        strip_authority(data)
        return revision, data, files if retain_files else originals
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, RecursionError):
        valid(False, "Invalid typed snapshot")


def _check_encoding(row):
    # JSON can contain escaped lone surrogates. Reject them even without a digest report.
    canonical(row).encode()


def _key_rows(name, rows, value):
    pk = metadata.tables[name].primary_key
    items = {canonical([row[c.name] for c in pk]): value(row) for row in rows}
    valid(len(items) == len(rows), "Duplicate primary key: " + name)
    return items


def readback(conn, root):
    return inventory(*capture(conn, root, retain_files=False)[1:])


def inventory(tables, files):
    report = {}
    for name, rows in sorted(tables.items()):
        report[name] = dict(sorted(_key_rows(name, rows, digest).items()))
    report["originals"] = {
        name: data.sha256 if isinstance(data, FileFingerprint) else sha(data)
        for name, data in sorted(files.items())
    }
    return report


def difference(before, after):
    result = {}
    for name in sorted(before.keys() | after.keys()):
        left, right = before.get(name, {}), after.get(name, {})
        if left != right:
            result[name] = {
                "removed": sorted(left.keys() - right.keys()),
                "added": sorted(right.keys() - left.keys()),
                "changed": sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
            }
    return result


def _upgrade(revision, tables):
    manifest = {"schema_revision": revision, "counts": {k: len(v) for k, v in tables.items()}}
    data, _ = upgrade_snapshot(tables, manifest, HEAD)
    return data


def convert(revision, tables):
    """Current revisions share their read-only rows. Legacy conversions work on a copy."""
    data = _upgrade(revision, tables)
    if revision != OLD:
        # From 0017 onward the archive table is provenance, not current state.
        return data
    notes = {n["id"]: n for n in data["notes"]}
    for archive in data["note_legacy_archives"]:
        note = notes.get(archive["id"])
        valid(
            note and note["archived_at"] in (None, archive["archived_at"]),
            "Unresolved archive conflict: " + archive["id"],
        )
        note["archived_at"] = archive["archived_at"]
    return data


def archive_report(tables):
    notes = {n["id"]: n for n in tables["notes"]}
    folders = {f["id"] for f in tables["folders"]}
    source = {a["id"]: a for a in tables["note_legacy_archives"]}
    return {
        "visible": sorted(k for k in source if notes.get(k, {}).get("state") == "active"),
        "main": sorted(k for k, n in notes.items() if n["archived_at"]),
        "moved": sorted(
            k for k, a in source.items() if k in notes and notes[k]["folder_id"] != a["folder_id"]
        ),
        "missing_folder": sorted(k for k, a in source.items() if a["folder_id"] not in folders),
        "trashed": sorted(k for k in source if notes.get(k, {}).get("state") == "trashed"),
        "dangling": sorted(source.keys() - notes.keys()),
    }
