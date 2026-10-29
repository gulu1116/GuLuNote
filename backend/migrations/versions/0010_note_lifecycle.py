"""Keep archived and recoverable notes distinct from permanent deletion."""

from alembic import op
from sqlalchemy.dialects import mysql
import sqlalchemy as sa

revision = "0010_lifecycle"
down_revision = "6f8bae938482"
branch_labels = depends_on = None


def upgrade():
    for table in ["notes", "folders"]:
        if table == "notes":
            op.add_column(table, sa.Column("archived_at", mysql.DATETIME(fsp=6)))
        op.add_column(table, sa.Column("trashed_at", mysql.DATETIME(fsp=6)))
        op.add_column(
            table,
            sa.Column("trash_group_id", mysql.CHAR(36, charset="ascii", collation="ascii_bin")),
        )


def downgrade():
    for table in ["notes", "folders"]:
        op.drop_column(table, "trash_group_id")
        op.drop_column(table, "trashed_at")
    op.drop_column("notes", "archived_at")
