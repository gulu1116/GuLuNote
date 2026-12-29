"""Explicit upgrades of verified backup data; never execute code from a package."""

from copy import deepcopy

from app.core.errors import require
from .validation import valid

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
    steps = REVISIONS[REVISIONS.index(source) + 1 : REVISIONS.index(target) + 1]
    counts = manifest.get("counts")
    valid(
        isinstance(tables, dict)
        and isinstance(counts, dict)
        and set(counts) == set(tables)
        and all(
            isinstance(rows, list) and type(counts[name]) is int and counts[name] == len(rows)
            for name, rows in tables.items()
        ),
        "旧备份数量不一致",
    )
    if "0017_library_safety" in steps:
        required = {
            "library_heads": {"library_id", "last_change_seq", "tree_revision", "search_revision"},
            "operation_receipts": {
                "library_id", "epoch", "operation_id", "request_hash", "http_status", "response_json",
            },
        }
        valid(
            not {"business_events", "library_history_epochs"} & tables.keys()
            and required.keys() <= tables.keys()
            and len(tables["library_heads"]) == 1
            and all(
                isinstance(row, dict) and row.keys() == fields
                and all(value is not None for value in row.values())
                for name, fields in required.items() for row in tables[name]
            ),
            "Invalid source library or receipt rows",
        )
    # 分步升级可能在后续表才发现错误，不向调用方暴露部分转换结果。
    try:
        tables = deepcopy(tables)
    except RecursionError:
        valid(False, "旧备份嵌套数据无法安全复制")

    def add_tables(names, error="旧备份包含新版本表"):
        for name in names:
            valid(name not in tables, error)
            tables[name] = []

    if "0010_lifecycle" in steps:
        for table, fields in [
            ("notes", ["archived_at", "trashed_at", "trash_group_id"]),
            ("folders", ["trashed_at", "trash_group_id"]),
        ]:
            valid(table in tables, "旧备份缺少必要表")
            for row in tables[table]:
                valid(
                    isinstance(row, dict) and not set(fields) & set(row),
                    "旧备份包含不匹配字段",
                )
                row.update({name: None for name in fields})
    if "0011_organization" in steps:
        add_tables(["ai_organization_batches", "ai_organization_operations"])
    if "0012_workflows" in steps:
        add_tables(["ai_automation_rules", "ai_created_artifacts", "ai_session_metadata"])
        inbox = next(
            (r["root_folder_id"] for r in tables.get("sections", []) if r["code"] == "inbox"), None
        )
        for note in tables["notes"]:
            valid("manual_folder" not in note, "旧备份字段不一致")
            note["manual_folder"] = note["folder_id"] != inbox
    if "0013_sources" in steps:
        add_tables(["ai_asset_documents"])
        for row in tables["ai_citations"]:
            valid(
                not {"source_kind", "source_id"} & set(row),
                "旧备份来源字段不一致",
            )
            row.update(source_kind="note", source_id=None)
    if "0014_evidence" in steps:
        for row in tables["ai_citations"]:
            valid("metadata_json" not in row, "旧备份元信息字段不一致")
            row["metadata_json"] = None
    if "0015_classification" in steps:
        add_tables(["ai_organization_drafts", "ai_classification_preferences", "note_legacy_archives"])
        for note in tables["notes"]:
            if note.get("archived_at"):
                tables["note_legacy_archives"].append({k: note[k] for k in ["id", "library_id", "folder_id", "archived_at"]})
                note["archived_at"] = None
    if "0016_knowledge" in steps:
        for preference in tables.get("ai_classification_preferences", []):
            preference.update(revision=1, updated_at=None)
        add_tables(["knowledge_collections", "knowledge_cards"])
    if "0017_library_safety" in steps:
        tables["business_events"] = []
        tables["library_history_epochs"] = []
        tables["library_heads"][0].update(write_seq=0, first_write_seq=None, authorization_version=1)
        for row in tables["operation_receipts"]:
            row.update(route=None, local_only=True)
    if "0018_note_recovery" in steps:
        required = {"id", "library_id", "note_id", "title", "markdown", "operation_id",
                    "content_hash", "created_at"}
        valid(
            not {"note_batches", "note_batch_items"} & tables.keys()
            and {"note_versions", "operation_receipts"} <= tables.keys()
            and all(isinstance(v, dict) and v.keys() == required
                    and all(x is not None for x in v.values()) for v in tables["note_versions"]),
            "Invalid legacy versions",
        )
        manual = set()
        for receipt in tables["operation_receipts"]:
            valid(
                isinstance(receipt, dict) and isinstance(receipt.get("response_json"), dict),
                "Invalid receipt",
            )
            data = receipt["response_json"]
            if data.get("snapshot_created") is True:
                manual.add(tuple(map(str, (receipt.get("library_id"), receipt.get("operation_id"),
                                           data.get("note_id"), data.get("snapshot_id")))))
        for row in tables["note_versions"]:
            key = tuple(str(row[k]) for k in ("library_id", "operation_id", "note_id", "id"))
            row["kind"] = "manual" if key in manual else "protected"
        tables["note_batches"] = []
        tables["note_batch_items"] = []
    if "0019_object_fields" in steps:
        for name in ("notes", "tasks"):
            fields = {"remark": None, "next_step": None}
            if name == "notes":
                fields["note_type"] = None
            valid(name in tables, "Missing object table")
            for row in tables[name]:
                valid(
                    isinstance(row, dict) and fields.keys().isdisjoint(row),
                    "Unexpected object fields",
                )
                row.update(fields)
    if "0020_event_history" in steps:
        valid("business_events" in tables, "Missing events")
        for event in tables["business_events"]:
            valid(
                isinstance(event, dict) and not {"timezone", "occurred_at"}.intersection(event),
                "Unexpected event fields",
            )
            event.update(timezone=None, occurred_at=None)
    if "0021_actions" in steps:
        add_tables(ACTION_TABLES, "Unexpected action table")
        for name, fields in ACTION_FIELDS.items():
            valid(name in tables, "Missing source table")
            for row in tables[name]:
                valid(fields.keys().isdisjoint(row), "Unexpected fields")
                row.update(fields)
                if name == "tasks" and row["completed_at"]:
                    row["status"] = "Done"
                if name == "notes":
                    row["content_updated_at"] = row["updated_at"]
    if "0022_projects" in steps:
        add_tables(PROJECT_TABLES, "Unexpected project table")
        for row in tables["tasks"]:
            valid("promoted_project_id" not in row, "Unexpected promotion")
            row["promoted_project_id"] = None
    if "0023_workspace" in steps:
        add_tables(WORKSPACE_TABLES, "Unexpected workspace table")
    if "0024_tools" in steps:
        add_tables(TOOLS_TABLES, "Unexpected tool table")
    return tables, {
        **manifest,
        "schema_revision": target,
        "migrated_from": source,
        "counts": {name: len(rows) for name, rows in tables.items()},
    }
