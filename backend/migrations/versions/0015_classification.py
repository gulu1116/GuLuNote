"""Restore legacy hidden notes and persist confirmed classification drafts."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0015_classification"
down_revision = "0014_evidence"
branch_labels = depends_on = None


def identity(name):
    return sa.Column(name, mysql.CHAR(36, charset="ascii", collation="ascii_bin"), nullable=False)


def upgrade():
    common = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_0900_bin")
    op.create_table(
        "ai_organization_drafts",
        identity("id"),
        identity("library_id"),
        identity("epoch"),
        sa.Column("selection_json", sa.JSON(), nullable=False),
        sa.Column("revision", mysql.BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.create_table(
        "ai_classification_preferences",
        identity("id"),
        identity("library_id"),
        sa.Column("keyword", sa.String(128), nullable=False),
        identity("folder_id"),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.create_table(
        "note_legacy_archives",
        identity("id"),
        identity("library_id"),
        identity("folder_id"),
        sa.Column("archived_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **common,
    )
    op.execute(
        "INSERT INTO note_legacy_archives SELECT id, library_id, folder_id, archived_at FROM notes WHERE archived_at IS NOT NULL"
    )
    op.execute("UPDATE notes SET archived_at=NULL WHERE archived_at IS NOT NULL")
    op.execute("UPDATE ai_automation_rules SET enabled=0, revision=revision+1 WHERE enabled=1")
    op.execute(
        "UPDATE jobs SET state='cancelled', cancel_requested=1 WHERE state IN ('pending','running','retry_wait') AND JSON_EXTRACT(payload_json, '$.rule_id') IS NOT NULL"
    )


def downgrade():
    op.execute(
        "UPDATE notes n JOIN note_legacy_archives a ON n.id=a.id SET n.archived_at=a.archived_at"
    )
    for name in ["note_legacy_archives", "ai_classification_preferences", "ai_organization_drafts"]:
        op.drop_table(name)
