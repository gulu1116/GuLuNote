from sqlalchemy import Date, Index, UniqueConstraint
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
    C("revision", COUNT, nullable=False),
    Index("ix_capture_days", "library_id", "day_key", "captured_at", "capture_id"),
)
