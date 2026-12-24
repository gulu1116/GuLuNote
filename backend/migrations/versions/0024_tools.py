"""Optional productivity tools. Freeze definitions independently of runtime models."""

from alembic import op
from sqlalchemy import Boolean, Column as C, Date, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, LONGTEXT

revision = "0024_tools"
down_revision = "0023_workspace"
branch_labels = depends_on = None


def upgrade():
    ID = CHAR(36, charset="ascii", collation="ascii_bin")
    COUNT = BIGINT(unsigned=True)
    TIME = DATETIME(fsp=6)
    TEXT = LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_bin")

    def table(name, *columns):
        op.create_table(
            name,
            *columns,
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_0900_bin",
        )

    table(
        "focus_sessions",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("active_library", ID),
        C("status", String(16), nullable=False),
        C("minutes", Integer, nullable=False),
        C("started_at", TIME, nullable=False),
        C("running_since", TIME),
        C("ended_at", TIME),
        C("segments", JSON, nullable=False),
        C("target", JSON),
        C("remark", String(512), nullable=False),
        C("revision", COUNT, nullable=False),
        UniqueConstraint("active_library"),
        Index("ix_focus_library_end", "library_id", "ended_at"),
    )

    table(
        "habits",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("title", String(128), nullable=False),
        C("icon", String(12), nullable=False),
        C("remark", String(512), nullable=False),
        C("area_id", ID),
        C("start_day", Date, nullable=False),
        C("end_day", Date),
        C("rules", JSON, nullable=False),
        C("breaks", JSON, nullable=False),
        C("status", String(16), nullable=False),
        C("position", Integer, nullable=False),
        C("revision", COUNT, nullable=False),
        Index("ix_habits_library_position", "library_id", "position"),
    )

    table(
        "habit_checks",
        C("library_id", ID, nullable=False),
        C("habit_id", ID, primary_key=True),
        C("day", Date, primary_key=True),
        C("remark", String(512), nullable=False),
        Index("ix_habit_checks_day", "library_id", "day"),
    )

    table(
        "routine_preferences",
        C("library_id", ID, primary_key=True),
        C("kind", String(32), primary_key=True),
        C("data", JSON, nullable=False),
    )

    table(
        "writing_drafts",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("note_id", ID, nullable=False),
        C("title", String(128), nullable=False),
        C("body", TEXT, nullable=False),
        C("original", TEXT),
        C("offset", COUNT),
        C("revision", COUNT, nullable=False),
        C("created_at", TIME, nullable=False),
        Index("ix_writing_drafts", "library_id", "note_id", "created_at"),
    )

    table(
        "writing_goals",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("note_id", ID, nullable=False),
        C("target", COUNT, nullable=False),
        C("deadline", Date),
        C("achieved", Date),
        C("created_at", TIME, nullable=False),
        Index("ix_writing_goals", "library_id", "note_id", "created_at"),
    )

    table(
        "occasions",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("title", String(512), nullable=False),
        C("target_date", Date, nullable=False),
        C("mode", String(16), nullable=False),
        C("recurrence", String(16), nullable=False),
        C("state", String(16), nullable=False),
        C("pinned", Boolean, nullable=False),
        C("bindings", JSON, nullable=False),
        C("revision", COUNT, nullable=False),
        C("updated_at", TIME, nullable=False),
    )


def downgrade():
    raise RuntimeError("Restore a pre-migration backup instead")
