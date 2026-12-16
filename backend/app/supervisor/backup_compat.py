"""Explicit upgrades of verified backup data; never execute code from a package."""

from app.core.errors import require

REVISIONS = [
    "6f8bae938482",
    "0010_lifecycle",
    "0011_organization",
    "0012_workflows",
    "0013_sources",
    "0014_evidence",
    "0015_classification",
    "0016_knowledge",
    "0017_library_safety",
]


def upgrade_snapshot(tables, manifest, target):
    source = manifest.get("schema_revision")
    if source == target:
        return tables, manifest
    require(
        source in REVISIONS
        and target in REVISIONS
        and REVISIONS.index(source) < REVISIONS.index(target),
        "SCHEMA_MISMATCH",
        "此备份版本不能直接升级恢复",
        422,
    )
    counts = manifest.get("counts")
    require(
        isinstance(tables, dict)
        and isinstance(counts, dict)
        and set(counts) == set(tables)
        and all(
            isinstance(rows, list) and type(counts[name]) is int and counts[name] == len(rows)
            for name, rows in tables.items()
        ),
        "INVALID_BACKUP",
        "旧备份数量不一致",
        422,
    )
    if source == "6f8bae938482":
        for table, fields in [
            ("notes", ["archived_at", "trashed_at", "trash_group_id"]),
            ("folders", ["trashed_at", "trash_group_id"]),
        ]:
            require(table in tables, "INVALID_BACKUP", "旧备份缺少必要表", 422)
            for row in tables[table]:
                require(
                    isinstance(row, dict) and not set(fields) & set(row),
                    "INVALID_BACKUP",
                    "旧备份包含不匹配字段",
                    422,
                )
                row.update({name: None for name in fields})
    if REVISIONS.index(source) < REVISIONS.index("0011_organization") <= REVISIONS.index(target):
        for name in ["ai_organization_batches", "ai_organization_operations"]:
            require(name not in tables, "INVALID_BACKUP", "旧备份包含新版本表", 422)
            tables[name] = []
    if REVISIONS.index(source) < REVISIONS.index("0012_workflows") <= REVISIONS.index(target):
        for name in ["ai_automation_rules", "ai_created_artifacts", "ai_session_metadata"]:
            require(name not in tables, "INVALID_BACKUP", "旧备份包含新版本表", 422)
            tables[name] = []
        inbox = next(
            (r["root_folder_id"] for r in tables.get("sections", []) if r["code"] == "inbox"), None
        )
        for note in tables["notes"]:
            require("manual_folder" not in note, "INVALID_BACKUP", "旧备份字段不一致", 422)
            note["manual_folder"] = note["folder_id"] != inbox
    if REVISIONS.index(source) < REVISIONS.index("0013_sources") <= REVISIONS.index(target):
        require("ai_asset_documents" not in tables, "INVALID_BACKUP", "旧备份包含新版本表", 422)
        tables["ai_asset_documents"] = []
        for row in tables["ai_citations"]:
            require(
                not {"source_kind", "source_id"} & set(row),
                "INVALID_BACKUP",
                "旧备份来源字段不一致",
                422,
            )
            row.update(source_kind="note", source_id=None)
    if REVISIONS.index(source) < REVISIONS.index("0014_evidence") <= REVISIONS.index(target):
        for row in tables["ai_citations"]:
            require("metadata_json" not in row, "INVALID_BACKUP", "旧备份元信息字段不一致", 422)
            row["metadata_json"] = None
    if REVISIONS.index(source) < REVISIONS.index("0015_classification") <= REVISIONS.index(target):
        for name in ["ai_organization_drafts", "ai_classification_preferences", "note_legacy_archives"]:
            require(name not in tables, "INVALID_BACKUP", "旧备份包含新版本表", 422)
            tables[name] = []
        for note in tables["notes"]:
            if note.get("archived_at"):
                tables["note_legacy_archives"].append({k: note[k] for k in ["id", "library_id", "folder_id", "archived_at"]})
                note["archived_at"] = None
    if REVISIONS.index(source) < REVISIONS.index("0016_knowledge") <= REVISIONS.index(target):
        for preference in tables.get("ai_classification_preferences", []):
            preference.update(revision=1, updated_at=None)
        for name in ["knowledge_collections", "knowledge_cards"]:
            require(name not in tables, "INVALID_BACKUP", "旧备份包含新版本表", 422)
            tables[name] = []
    if target == "0017_library_safety":
        for name in ["business_events", "library_history_epochs"]:
            require(name not in tables, "INVALID_BACKUP", "Unexpected history table", 422)
            tables[name] = []
        for row in tables["library_heads"]:
            require(not {"write_seq", "first_write_seq", "authorization_version"} & row.keys(),
                    "INVALID_BACKUP", "Unexpected library fields", 422)
            row.update(write_seq=0, first_write_seq=None, authorization_version=1)
        for row in tables["operation_receipts"]:
            require(not {"route", "local_only"} & row.keys(), "INVALID_BACKUP", "Unexpected receipt fields", 422)
            row.update(route=None, local_only=True)
    return tables, {
        **manifest,
        "schema_revision": target,
        "migrated_from": source,
        "counts": {name: len(rows) for name, rows in tables.items()},
    }
