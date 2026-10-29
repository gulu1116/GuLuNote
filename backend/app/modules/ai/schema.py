from app.infrastructure.schema import C, CHAR, COUNT, ID, JSON, String, TEXT, TIME, Index, table

providers = table(
    "provider_configs",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("display_name", String(128), nullable=False),
    C("kind", String(64), nullable=False),
    C("endpoint", String(1024), nullable=False),
    C("model", String(255), nullable=False),
    C("revision", COUNT, nullable=False),
    C("secret_ref", ID),
    C("parameters_json", JSON, nullable=False),
)
requests = table(
    "ai_requests",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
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
    C("note_id", ID, nullable=False),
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

batches = table(
    "ai_organization_batches",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
    C("provider_id", ID, nullable=False),
    C("items_json", JSON, nullable=False),
    C("created_at", TIME, nullable=False),
    Index("ix_ai_batches_library", "library_id", "epoch", "created_at"),
)
operations = table(
    "ai_organization_operations",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("epoch", ID, nullable=False),
    C("note_id", ID, nullable=False),
    C("request_id", ID, nullable=False),
    C("state", String(24), nullable=False),
    C("payload_json", JSON, nullable=False),
    C("created_at", TIME, nullable=False),
    Index("ix_ai_operations_note", "library_id", "note_id", "created_at"),
)
