"""Nullable built-in object fields."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0019_object_fields"
down_revision = "0018_note_recovery"
branch_labels = depends_on = None


def upgrade():
    op.add_column("notes", sa.Column("note_type", sa.String(128)))
    for table in ("notes", "tasks"):
        op.add_column(table, sa.Column("remark", mysql.LONGTEXT()))
        op.add_column(table, sa.Column("next_step", sa.String(512)))
