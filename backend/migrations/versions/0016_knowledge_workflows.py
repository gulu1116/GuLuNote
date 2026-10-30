"""Saved smart queries and source-aware project, study and editing artifacts."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0016_knowledge"
down_revision = "0015_classification"
branch_labels = depends_on = None


def identity(name, nullable=False):
    return sa.Column(
        name, mysql.CHAR(36, charset="ascii", collation="ascii_bin"), nullable=nullable
    )


def upgrade():
    op.add_column(
        "ai_classification_preferences",
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False, server_default="1"),
    )
    op.add_column(
        "ai_classification_preferences",
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=True),
    )
    common = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table(
        "knowledge_collections",
        identity("id"),
        identity("library_id"),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("filters_json", sa.JSON(), nullable=False),
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.create_table(
        "knowledge_cards",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("body", mysql.LONGTEXT(), nullable=False),
        identity("request_id"),
        sa.Column("slot", sa.String(64), nullable=False),
        identity("note_id", True),
        *[
            sa.Column(n, sa.JSON(), nullable=False)
            for n in ["sources_json", "scope_json", "payload_json"]
        ],
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("library_id", "epoch", "request_id", "slot"),
        **common,
    )
    op.create_index(
        "ix_knowledge_cards_library", "knowledge_cards", ["library_id", "kind", "updated_at"]
    )


def downgrade():
    op.drop_table("knowledge_cards")
    op.drop_table("knowledge_collections")
    op.drop_column("ai_classification_preferences", "updated_at")
    op.drop_column("ai_classification_preferences", "revision")
