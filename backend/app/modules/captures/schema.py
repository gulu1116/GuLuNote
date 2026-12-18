from sqlalchemy import Boolean, CHAR, Date, Index, UniqueConstraint
from app.infrastructure.schema import C, COUNT, ID, String, TEXT, TIME, table


period_bindings = table(
    "period_bindings",
    C("library_id", ID, primary_key=True),
    C("kind", String(16), primary_key=True),
    C("day_key", Date, primary_key=True),
    C("note_id", ID, nullable=False),
    C("block_id", ID, nullable=False),
    C("revision", COUNT, nullable=False),
    UniqueConstraint("note_id", name="uq_period_note"),
    UniqueConstraint("block_id", name="uq_period_block"),
)

captures = table(
    "captures",
    C("capture_id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("captured_at", TIME, nullable=False),
    C("timezone", String(64), nullable=False),
    C("day_key", Date, nullable=False),
    C("synced_at", TIME, nullable=False),
    C("body", TEXT, nullable=False),
    C("source_id", ID),
    C("processed", Boolean, nullable=False, server_default="0"),
    C("trashed_at", TIME),
    C("initial_hash", CHAR(64)),
    C("revision", COUNT, nullable=False),
    Index("ix_capture_days", "library_id", "day_key", "captured_at", "capture_id"),
)

capture_entries = table(
    "capture_entries",
    C("library_id", ID, primary_key=True),
    C("capture_id", ID, primary_key=True),
    C("note_id", ID, nullable=False),
    C("block_id", ID, nullable=False),
    C("revision", COUNT, nullable=False),
    Index("ix_entries_note", "library_id", "note_id"),
)

inline_todos = table(
    "inline_todos",
    C("library_id", ID, primary_key=True),
    C("source_type", String(16), primary_key=True),
    C("source_id", ID, primary_key=True),
    C("line_id", ID, primary_key=True),
    C("source_revision", COUNT, nullable=False),
    C("block_id", ID, nullable=False),
    C("line_hash", CHAR(64), nullable=False),
    C("checked", Boolean, nullable=False),
    C("heading", TEXT, nullable=False),
    C("path", TEXT, nullable=False),
    C("position", COUNT, nullable=False),
    C("excerpt", TEXT, nullable=False),
)

conversions = table(
    "conversions",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("operation_id", ID, nullable=False),
    C("source_type", String(16), nullable=False),
    C("source_id", ID, nullable=False),
    C("source_before", COUNT, nullable=False),
    C("source_revision", COUNT, nullable=False),
    C("block_id", ID),
    C("line_id", ID),
    C("checked_before", Boolean),
    C("processed_before", Boolean),
    C("check_source", Boolean, nullable=False),
    C("target_type", String(16), nullable=False),
    C("target_id", ID, nullable=False),
    C("target_revision", COUNT, nullable=False),
    C("target_hash", CHAR(64), nullable=False),
    C("created_at", TIME, nullable=False),
    C("undone_at", TIME),
    UniqueConstraint("library_id", "operation_id", name="uq_conversion_op"),
    Index("ix_conversion_source", "library_id", "source_type", "source_id", "line_id"),
    Index("ix_conversion_target", "library_id", "target_type", "target_id"),
)
