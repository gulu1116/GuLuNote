"""Preserve pre-restore versions and fixed batch selections."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0018_note_recovery"
down_revision = "0017_library_safety"
branch_labels = depends_on = None


def upgrade():
    identity = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
    options = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.add_column("note_versions", sa.Column("kind", sa.String(16), nullable=False, server_default="protected"))
    op.execute("""
        UPDATE note_versions v JOIN operation_receipts r
          ON r.library_id=v.library_id AND r.operation_id=v.operation_id
        SET v.kind='manual'
        WHERE r.response_json->>'$.snapshot_id'=v.id
          AND r.response_json->>'$.note_id'=v.note_id
          AND r.response_json->>'$.snapshot_created'='true'
    """)
    op.create_table(
        "note_batches",
        sa.Column("id", identity, primary_key=True),
        sa.Column("library_id", identity, nullable=False),
        sa.Column("epoch", identity, nullable=False),
        sa.Column("parameters", sa.JSON, nullable=False),
        sa.Column("expires_at", mysql.DATETIME(fsp=6), nullable=False),
        **options,
    )
    op.create_table(
        "note_batch_items",
        sa.Column("batch_id", identity, primary_key=True),
        sa.Column("note_id", identity, primary_key=True),
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        **options,
    )


def downgrade():
    raise RuntimeError("Restore a verified snapshot instead of dropping history")
