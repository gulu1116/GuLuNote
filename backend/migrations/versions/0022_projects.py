"""Projects, areas and typed task relationships."""

from alembic import op
from sqlalchemy import Boolean, CHAR, UniqueConstraint, Column as C, JSON, Date, Index, String
from sqlalchemy.dialects import mysql

revision = "0022_projects"
down_revision = "0021_actions"
branch_labels = depends_on = None

ID = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
COUNT = mysql.BIGINT(unsigned=True)
TIME = mysql.DATETIME(fsp=6)
TEXT = mysql.LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_bin")


def table(name, *columns):
    op.create_table(
        name,
        *columns,
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_bin",
    )


def upgrade():
    op.add_column("tasks", C("promoted_project_id", ID))

    def subject(name, *extra):
        return table(
            name,
            C("id", ID, primary_key=True),
            C("library_id", ID, nullable=False),
            C("title", String(512), nullable=False),
            C("description", TEXT, nullable=False, server_default=None),
            C("next_step", String(512), nullable=False),
            C("status", String(20), nullable=False),
            C("end_date", Date),
            C("revision", COUNT, nullable=False),
            C("updated_at", TIME, nullable=False),
            *extra,
        )

    subject("areas")
    subject(
        "projects",
        C("parent_id", ID),
        C("start_date", Date),
        C("completed_at", TIME),
        C("milestones", JSON, nullable=False),
        C("origin", JSON),
    )
    table(
        "project_links",
        C("library_id", ID, nullable=False),
        C("owner_type", String(16), primary_key=True),
        C("owner_id", ID, primary_key=True),
        C("kind", String(16), primary_key=True),
        C("target_id", ID, primary_key=True),
        C("role", String(16), nullable=False),
        Index("ix_project_target", "library_id", "kind", "target_id"),
    )
    table(
        "task_relations",
        C("library_id", ID, nullable=False),
        C("task_id", ID, primary_key=True),
        C("kind", String(16), primary_key=True),
        C("target_id", ID, primary_key=True),
        Index("ix_task_relation_target", "library_id", "kind", "target_id"),
    )
    table(
        "object_fields",
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("kind", String(16), nullable=False),
        C("title", String(128), nullable=False),
        C("type", String(16), nullable=False),
        C("revision", COUNT, nullable=False),
    )
    table(
        "object_values",
        C("library_id", ID, nullable=False),
        C("field_id", ID, primary_key=True),
        C("target_id", ID, primary_key=True),
        C("value", JSON, nullable=False),
    )

    def resource(name, *columns):
        return table(
            name,
            C("id", ID, primary_key=True),
            C("library_id", ID, nullable=False),
            C("title", String(512), nullable=False),
            C("created_at", TIME, nullable=False),
            C("revision", COUNT, nullable=False),
            *columns,
        )

    resource(
        "clips",
        C("url", TEXT, nullable=False),
        C("duplicate_key", CHAR(64)),
        C("media", String(32), nullable=False),
        C("note_id", ID),
        C("asset_id", ID),
        C("author", String(255), nullable=False),
        C("published", Date),
        C("tags", JSON, nullable=False),
        C("excerpt", TEXT, nullable=False),
        C("annotation", TEXT, nullable=False),
        C("derived", JSON, nullable=False),
        C("archived", Boolean, nullable=False),
        C("status", String(16), nullable=False),
        C("progress", String(64), nullable=False),
        C("previous_status", String(16)),
        C("read_at", TIME),
        Index("ix_clip_source", "library_id", "duplicate_key"),
    )

    resource(
        "outcomes",
        C("project_id", ID),
        C("task_id", ID),
        C("kind", String(16), nullable=False),
        C("content", TEXT, nullable=False),
        C("note_id", ID),
        C("note_revision", COUNT),
        C("asset_ids", JSON, nullable=False),
        C("version_note", String(512), nullable=False),
        C("delivered", Date, nullable=False),
        C("is_primary", Boolean, nullable=False),
    )

    resource("saved_views", C("filters", JSON, nullable=False))
    resource("favorite_groups", UniqueConstraint("library_id", "title"))
    table(
        "favorite_members",
        C("library_id", ID, primary_key=True),
        C("kind", String(16), primary_key=True),
        C("target_id", ID, primary_key=True),
        C("group_id", ID),
    )


def downgrade():
    raise RuntimeError("Restore a pre-migration backup instead")
