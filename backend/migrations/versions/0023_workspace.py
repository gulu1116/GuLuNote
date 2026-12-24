"""Templates and scheduled reminders."""

from alembic import op

revision = "0023_workspace"
down_revision = "0022_projects"
branch_labels = depends_on = None


def upgrade():
    from sqlalchemy import Column as C, Index, JSON, String, UniqueConstraint
    from sqlalchemy.dialects import mysql

    ID = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
    TIME = mysql.DATETIME(fsp=6)

    def table(name, *cols):
        op.create_table(
            name,
            C("id", ID, primary_key=True),
            C("library_id", ID, nullable=False),
            *cols,
            mysql_engine="InnoDB",
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_0900_bin",
        )

    table(
        "templates",
        C("title", String(512), nullable=False),
        C("kind", String(16), nullable=False),
        C("body", mysql.LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_bin"), nullable=False),
        C("steps", JSON, nullable=False),
        C("folder_id", ID),
        C("revision", mysql.BIGINT(unsigned=True), nullable=False),
        C("updated_at", TIME, nullable=False),
    )
    table(
        "reminders",
        C("epoch", ID, nullable=False),
        C("entity_type", String(16), nullable=False),
        C("entity_id", ID, nullable=False),
        C("due_at", TIME, nullable=False),
        C("rules", JSON, nullable=False),
        C("devices", JSON, nullable=False),
        UniqueConstraint("library_id", "epoch", "entity_type", "entity_id", "due_at"),
        Index("ix_reminders_due", "library_id", "epoch", "due_at"),
    )


def downgrade():
    raise RuntimeError("Restore a pre-migration backup instead")
