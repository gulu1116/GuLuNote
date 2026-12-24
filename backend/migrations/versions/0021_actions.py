"""Task time precision, capture ownership and day records."""
from alembic import op
from sqlalchemy import Boolean, CHAR, Column as C, Date, Index, String, UniqueConstraint
from sqlalchemy.dialects import mysql

revision = "0021_actions"
down_revision = "0020_event_history"
branch_labels = depends_on = None

ID = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
COUNT = mysql.BIGINT(unsigned=True)
TIME = mysql.DATETIME(fsp=6)
TEXT = mysql.LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_bin")


def table(name, *columns):
    op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4",
                    mysql_collate="utf8mb4_0900_bin")


def upgrade():
    for column in (
        C("status", String(16), nullable=False, server_default="Todo"),
        C("priority", String(16), nullable=False, server_default="normal"),
        C("task_type", String(16), nullable=False, server_default="todo"),
        C("start_date", Date),
        C("start_utc", TIME),
        C("start_timezone", String(64)),
        C("end_utc", TIME),
        C("end_timezone", String(64)),
        C("previous_status", String(16)),
        C("cancelled_at", TIME),
        C("cancel_reason", TEXT),
        C("trashed_at", TIME),
    ):
        op.add_column("tasks", column)
    op.execute("UPDATE tasks SET status='Done' WHERE completed_at IS NOT NULL")
    op.add_column("libraries", C("action_defaults", Boolean, nullable=False, server_default="0"))
    op.add_column("notes", C("content_updated_at", TIME))
    op.add_column("notes", C("content_inferred", Boolean, nullable=False, server_default="0"))
    op.execute("UPDATE notes SET content_updated_at=updated_at, content_inferred=1")
    for name, owner in (("uploads", "note_id"), ("assets", "owner_note_id")):
        op.alter_column(name, owner, nullable=True, existing_type=ID)
        op.add_column(name, C("capture_id", ID))
        op.create_check_constraint("ck_" + name + "_owner", name,
                                   f"({owner} IS NULL) <> (capture_id IS NULL)")
    op.add_column("uploads", C("capture_authorization", COUNT))
    table(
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

    table(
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

    table(
        "capture_entries",
        C("library_id", ID, primary_key=True),
        C("capture_id", ID, primary_key=True),
        C("note_id", ID, nullable=False),
        C("block_id", ID, nullable=False),
        C("revision", COUNT, nullable=False),
        Index("ix_entries_note", "library_id", "note_id"),
    )

    table(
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

    table(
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
