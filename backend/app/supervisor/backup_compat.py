"""Explicit upgrades of verified backup data; never execute code from a package."""

from copy import deepcopy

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
    "0018_note_recovery",
    "0019_object_fields",
    "0020_event_history",
    "0021_actions",
    "0022_projects",
    "0023_workspace",
    "0024_tools",
]
WORKSPACE_TABLES = ("templates", "reminders")
TOOLS_TABLES = ("focus_sessions", "habits", "habit_checks", "routine_preferences", "writing_drafts", "writing_goals", "occasions")
PROJECT_TABLES = ("areas", "projects", "project_links", "task_relations", "object_fields", "object_values", "clips", "outcomes", "saved_views", "favorite_groups", "favorite_members")
ACTION_TABLES = ("captures", "capture_entries", "period_bindings", "inline_todos", "conversions")
ACTION_FIELDS = {
    "libraries": dict(action_defaults=False),
    "notes": dict(content_updated_at=None, content_inferred=True),
    "assets": dict(capture_id=None),
    "uploads": dict(capture_id=None, capture_authorization=None),
    "tasks": dict(status="Todo", task_type="todo", priority="normal", start_date=None,
                  start_utc=None, start_timezone=None, end_utc=None, end_timezone=None,
                  previous_status=None, cancelled_at=None, cancel_reason=None, trashed_at=None),
}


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
    if REVISIONS.index(source) < REVISIONS.index("0017_library_safety") <= REVISIONS.index(target):
        required = {
            "library_heads": {"library_id", "last_change_seq", "tree_revision", "search_revision"},
            "operation_receipts": {
                "library_id", "epoch", "operation_id", "request_hash", "http_status", "response_json",
            },
        }
        require(
            not {"business_events", "library_history_epochs"} & tables.keys()
            and required.keys() <= tables.keys()
            and len(tables["library_heads"]) == 1
            and all(
                isinstance(row, dict) and row.keys() == fields
                and all(value is not None for value in row.values())
                for name, fields in required.items() for row in tables[name]
            ),
            "INVALID_BACKUP",
            "Invalid source library or receipt rows",
            422,
        )
    # 分步升级可能在后续表才发现错误，不向调用方暴露部分转换结果。
    try:
        tables = deepcopy(tables)
    except RecursionError:
        require(False, "INVALID_BACKUP", "旧备份嵌套数据无法安全复制", 422)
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
    if REVISIONS.index(source) < REVISIONS.index("0017_library_safety") <= REVISIONS.index(target):
        tables["business_events"] = []
        tables["library_history_epochs"] = []
        tables["library_heads"][0].update(write_seq=0, first_write_seq=None, authorization_version=1)
        for row in tables["operation_receipts"]:
            row.update(route=None, local_only=True)
    if REVISIONS.index(source) < REVISIONS.index("0018_note_recovery") <= REVISIONS.index(target):
        required = {"id", "library_id", "note_id", "title", "markdown", "operation_id",
                    "content_hash", "created_at"}
        require(
            not {"note_batches", "note_batch_items"} & tables.keys()
            and {"note_versions", "operation_receipts"} <= tables.keys()
            and all(isinstance(v, dict) and v.keys() == required
                    and all(x is not None for x in v.values()) for v in tables["note_versions"]),
            "INVALID_BACKUP", "Invalid legacy versions", 422,
        )
        manual = set()
        for receipt in tables["operation_receipts"]:
            require(isinstance(receipt, dict) and isinstance(receipt.get("response_json"), dict),
                    "INVALID_BACKUP", "Invalid receipt", 422)
            data = receipt["response_json"]
            if data.get("snapshot_created") is True:
                manual.add(tuple(map(str, (receipt.get("library_id"), receipt.get("operation_id"),
                                           data.get("note_id"), data.get("snapshot_id")))))
        for row in tables["note_versions"]:
            key = tuple(str(row[k]) for k in ("library_id", "operation_id", "note_id", "id"))
            row["kind"] = "manual" if key in manual else "protected"
        tables["note_batches"] = []
        tables["note_batch_items"] = []
    if REVISIONS.index(source) < REVISIONS.index("0019_object_fields") <= REVISIONS.index(target):
        for name in ("notes", "tasks"):
            fields = {"remark": None, "next_step": None}
            if name == "notes":
                fields["note_type"] = None
            require(name in tables, "INVALID_BACKUP", "Missing object table", 422)
            for row in tables[name]:
                require(isinstance(row, dict) and fields.keys().isdisjoint(row),
                        "INVALID_BACKUP", "Unexpected object fields", 422)
                row.update(fields)
    if REVISIONS.index(source) < REVISIONS.index("0020_event_history") <= REVISIONS.index(target):
        require("business_events" in tables, "INVALID_BACKUP", "Missing events", 422)
        for event in tables["business_events"]:
            require(isinstance(event, dict) and not {"timezone", "occurred_at"}.intersection(event),
                    "INVALID_BACKUP", "Unexpected event fields", 422)
            event.update(timezone=None, occurred_at=None)
    if REVISIONS.index(source) < REVISIONS.index("0021_actions") <= REVISIONS.index(target):
        for name in ACTION_TABLES:
            require(name not in tables, "INVALID_BACKUP", "Unexpected action table", 422)
            tables[name] = []
        for name, fields in ACTION_FIELDS.items():
            require(name in tables, "INVALID_BACKUP", "Missing source table", 422)
            for row in tables[name]:
                require(fields.keys().isdisjoint(row), "INVALID_BACKUP", "Unexpected fields", 422)
                row.update(fields)
                if name == "tasks" and row["completed_at"]:
                    row["status"] = "Done"
                if name == "notes":
                    row["content_updated_at"] = row["updated_at"]
    if REVISIONS.index(source) < REVISIONS.index("0022_projects") <= REVISIONS.index(target):
        for name in PROJECT_TABLES:
            require(name not in tables, "INVALID_BACKUP", "Unexpected project table", 422)
            tables[name] = []
        for row in tables["tasks"]:
            require("promoted_project_id" not in row, "INVALID_BACKUP", "Unexpected promotion", 422)
            row["promoted_project_id"] = None
    if REVISIONS.index(source) < REVISIONS.index("0023_workspace") <= REVISIONS.index(target):
        for name in WORKSPACE_TABLES:
            require(name not in tables, "INVALID_BACKUP", "Unexpected workspace table", 422)
            tables[name] = []
    if REVISIONS.index(source) < REVISIONS.index("0024_tools") <= REVISIONS.index(target):
        for name in TOOLS_TABLES:
            require(name not in tables, "INVALID_BACKUP", "Unexpected tool table", 422)
            tables[name] = []
    return tables, {
        **manifest,
        "schema_revision": target,
        "migrated_from": source,
        "counts": {name: len(rows) for name, rows in tables.items()},
    }
