from app.infrastructure.schema import (
    C,
    CHAR,
    COUNT,
    ID,
    JSON,
    String,
    TEXT,
    TIME,
    Index,
    Boolean,
    UniqueConstraint,
    epoch_entity,
    library_entity,
    table,
)

providers = library_entity(
    "provider_configs",
    C("display_name", String(128), nullable=False),
    C("kind", String(64), nullable=False),
    C("endpoint", String(1024), nullable=False),
    C("model", String(255), nullable=False),
    C("revision", COUNT, nullable=False),
    C("secret_ref", ID),
    C("parameters_json", JSON, nullable=False),
)
requests = epoch_entity(
    "ai_requests",
    C("provider_id", ID, nullable=False),
    C("provider_revision", COUNT, nullable=False),
    C("kind", String(32), nullable=False),
    C("scope_json", JSON, nullable=False),
    C("scope_hash", CHAR(64), nullable=False),
    C("state", String(32), nullable=False),
    C("dispatch_state", String(32), nullable=False),
    C("question", TEXT, nullable=False),
    C("result_json", JSON),
    C("job_id", ID, nullable=False),
    C("session_id", ID, nullable=False),
    C("created_at", TIME, nullable=False),
)
citations = table(
    "ai_citations",
    C("request_id", ID, primary_key=True),
    C("evidence_id", String(16), primary_key=True),
    C("note_id", ID),
    C("source_kind", String(16), nullable=False, server_default="note"),
    C("source_id", ID),
    C("metadata_json", JSON),
    C("source_revision", COUNT, nullable=False),
    C("content_hash", CHAR(64), nullable=False),
    C("title", String(512), nullable=False),
    C("path_json", JSON, nullable=False),
    C("excerpt", TEXT, nullable=False),
    C("anchor", String(128), nullable=False),
    C("state", String(24), nullable=False),
)
analyses = table(
    "ai_analyses",
    C("id", ID, primary_key=True),
    C("note_id", ID, nullable=False),
    C("source_revision", COUNT, nullable=False),
    C("content_hash", CHAR(64), nullable=False),
    C("tree_revision", COUNT, nullable=False),
    C("result_json", JSON),
    C("state", String(24), nullable=False),
)
events = table(
    "ai_events",
    C("request_id", ID, primary_key=True),
    C("event_id", COUNT, primary_key=True),
    C("event_type", String(32), nullable=False),
    C("payload_json", JSON, nullable=False),
)

batches = epoch_entity(
    "ai_organization_batches",
    C("provider_id", ID, nullable=False),
    C("items_json", JSON, nullable=False),
    C("created_at", TIME, nullable=False),
    Index("ix_ai_batches_library", "library_id", "epoch", "created_at"),
)
operations = epoch_entity(
    "ai_organization_operations",
    C("note_id", ID, nullable=False),
    C("request_id", ID, nullable=False),
    C("state", String(24), nullable=False),
    C("payload_json", JSON, nullable=False),
    C("created_at", TIME, nullable=False),
    Index("ix_ai_operations_note", "library_id", "note_id", "created_at"),
)

rules = library_entity(
    "ai_automation_rules",
    C("name", String(128), nullable=False),
    C("source_folder_id", ID, nullable=False),
    C("provider_id", ID, nullable=False),
    C("mode", String(24), nullable=False),
    C("target_folder_id", ID),
    C("keywords_json", JSON, nullable=False),
    C("tag_names_json", JSON, nullable=False),
    C("enabled", Boolean, nullable=False),
    C("revision", COUNT, nullable=False),
    C("daily_limit", COUNT, nullable=False),
    C("created_at", TIME, nullable=False),
)
artifacts = epoch_entity(
    "ai_created_artifacts",
    C("request_id", ID, nullable=False),
    C("action_key", String(64), nullable=False),
    C("entity_kind", String(16), nullable=False),
    C("entity_id", ID, nullable=False),
    C("source_note_ids", JSON, nullable=False),
    C("created_at", TIME, nullable=False),
    UniqueConstraint("library_id", "epoch", "request_id", "action_key"),
)
sessions = epoch_entity(
    "ai_session_metadata",
    C("title", String(128), nullable=False),
    C("updated_at", TIME, nullable=False),
)

organization_drafts = epoch_entity(
    "ai_organization_drafts",
    C("selection_json", JSON, nullable=False),
    C("revision", COUNT, nullable=False),
)
classification_preferences = library_entity(
    "ai_classification_preferences",
    C("keyword", String(128), nullable=False),
    C("folder_id", ID, nullable=False),
    C("enabled", Boolean, nullable=False),
    C("revision", COUNT, nullable=False, server_default="1"),
    C("updated_at", TIME),
)
legacy_archives = library_entity(
    "note_legacy_archives",
    C("folder_id", ID, nullable=False),
    C("archived_at", TIME, nullable=False),
)

documents = table(
    "ai_asset_documents",
    C("asset_id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("sha256", CHAR(64), nullable=False),
    C("state", String(24), nullable=False),
    C("job_id", ID, nullable=False),
    C("pages_json", JSON, nullable=False),
    C("coverage_json", JSON, nullable=False),
)

collections = library_entity(
    "knowledge_collections",
    C("name", String(128), nullable=False),
    C("filters_json", JSON, nullable=False),
    C("revision", COUNT, nullable=False),
    C("updated_at", TIME, nullable=False),
)
knowledge_cards = epoch_entity(
    "knowledge_cards",
    C("kind", String(24), nullable=False),
    C("title", String(512), nullable=False),
    C("body", TEXT, nullable=False),
    C("request_id", ID, nullable=False),
    C("slot", String(64), nullable=False),
    C("note_id", ID),
    C("sources_json", JSON, nullable=False),
    C("scope_json", JSON, nullable=False),
    C("payload_json", JSON, nullable=False),
    C("revision", COUNT, nullable=False),
    C("created_at", TIME, nullable=False),
    C("updated_at", TIME, nullable=False),
    UniqueConstraint("library_id", "epoch", "request_id", "slot"),
    Index("ix_knowledge_cards_library", "library_id", "kind", "updated_at"),
)
