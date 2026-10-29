"""Persist organization batches and reversible changes."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0011_organization"
down_revision = "0010_lifecycle"
branch_labels = depends_on = None


def identity(name):
    return sa.Column(name, mysql.CHAR(36, charset="ascii", collation="ascii_bin"), nullable=False)


def upgrade():
    common = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table(
        "ai_organization_batches",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        identity("provider_id"),
        sa.Column("items_json", sa.JSON(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.create_table(
        "ai_organization_operations",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        identity("note_id"),
        identity("request_id"),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )

    op.create_index(
        "ix_ai_batches_library", "ai_organization_batches", ["library_id", "epoch", "created_at"]
    )
    op.create_index(
        "ix_ai_operations_note",
        "ai_organization_operations",
        ["library_id", "note_id", "created_at"],
    )


def downgrade():
    op.drop_table("ai_organization_operations")
    op.drop_table("ai_organization_batches")
