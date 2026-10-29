"""Versioned PDF text cache and explicit source types for knowledge evidence."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0013_sources"
down_revision = "0012_workflows"
branch_labels = depends_on = None


def upgrade():
    identity = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
    op.alter_column("ai_citations", "note_id", existing_type=identity, nullable=True)
    op.add_column(
        "ai_citations",
        sa.Column("source_kind", sa.String(16), nullable=False, server_default="note"),
    )
    op.add_column("ai_citations", sa.Column("source_id", identity, nullable=True))
    op.create_table(
        "ai_asset_documents",
        sa.Column("asset_id", identity, primary_key=True),
        sa.Column("library_id", identity, nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("job_id", identity, nullable=False),
        sa.Column("pages_json", sa.JSON(), nullable=False),
        sa.Column("coverage_json", sa.JSON(), nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_bin",
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM ai_citations WHERE note_id IS NULL")):
        raise RuntimeError("待办来源记录需要当前版本；请先导出或备份再选择兼容版本")
    op.drop_table("ai_asset_documents")
    op.drop_column("ai_citations", "source_id")
    op.drop_column("ai_citations", "source_kind")
    op.alter_column(
        "ai_citations",
        "note_id",
        existing_type=mysql.CHAR(36, charset="ascii", collation="ascii_bin"),
        nullable=False,
    )
