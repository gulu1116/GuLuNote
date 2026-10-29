"""Explicit automation, created outputs and named conversations."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0012_workflows"
down_revision = "0011_organization"
branch_labels = depends_on = None


def identity(name, nullable=False):
    return sa.Column(
        name, mysql.CHAR(36, charset="ascii", collation="ascii_bin"), nullable=nullable
    )


def upgrade():
    op.add_column(
        "notes", sa.Column("manual_folder", sa.Boolean(), nullable=False, server_default="0")
    )
    op.execute(
        "UPDATE notes SET manual_folder = (folder_id NOT IN (SELECT root_folder_id FROM sections WHERE code = 'inbox'))"
    )
    common = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table(
        "ai_automation_rules",
        identity("id"),
        identity("library_id"),
        sa.Column("name", sa.String(128), nullable=False),
        identity("source_folder_id"),
        identity("provider_id"),
        sa.Column("mode", sa.String(24), nullable=False),
        identity("target_folder_id", True),
        sa.Column("keywords_json", sa.JSON(), nullable=False),
        sa.Column("tag_names_json", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("daily_limit", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.create_table(
        "ai_created_artifacts",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        identity("request_id"),
        sa.Column("action_key", sa.String(64), nullable=False),
        sa.Column("entity_kind", sa.String(16), nullable=False),
        identity("entity_id"),
        sa.Column("source_note_ids", sa.JSON(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("library_id", "epoch", "request_id", "action_key"),
        **common,
    )
    op.create_table(
        "ai_session_metadata",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )


def downgrade():
    for table in ["ai_session_metadata", "ai_created_artifacts", "ai_automation_rules"]:
        op.drop_table(table)
    op.drop_column("notes", "manual_folder")
