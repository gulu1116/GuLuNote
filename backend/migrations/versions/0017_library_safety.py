"""Library cutover watermark, scoped receipts and immutable business history."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0017_library_safety"
down_revision = "0016_knowledge"
branch_labels = depends_on = None


def upgrade():
    count = mysql.BIGINT(unsigned=True)
    identity = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
    options = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.add_column("library_heads", sa.Column("write_seq", count, nullable=False, server_default="0"))
    op.add_column("library_heads", sa.Column("first_write_seq", count))
    op.add_column("library_heads", sa.Column("authorization_version", count, nullable=False, server_default="1"))
    op.add_column("operation_receipts", sa.Column("route", sa.String(512)))
    op.add_column("operation_receipts", sa.Column("local_only", sa.Boolean, nullable=False, server_default="1"))
    op.create_table(
        "business_events",
        sa.Column("library_id", identity, primary_key=True),
        sa.Column("id", identity, primary_key=True),
        sa.Column("epoch", identity, nullable=False),
        sa.Column("operation_id", identity, nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", identity, nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("item", sa.Integer, nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("before_revision", count),
        sa.Column("after_revision", count),
        sa.Column("effective_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("library_day", sa.Date, nullable=False),
        sa.Column("due_date", sa.Date),
        sa.Column("delta", sa.JSON, nullable=False),
        sa.UniqueConstraint("library_id", "epoch", "operation_id", "entity_type", "entity_id", "action", "item"),
        **options,
    )
    op.create_table(
        "library_history_epochs",
        sa.Column("library_id", identity, primary_key=True),
        sa.Column("epoch", identity, primary_key=True),
        **options,
    )


def downgrade():
    raise RuntimeError("Restore a verified snapshot instead of dropping history")
