"""Keep historical time zones unknown until recorded."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0020_event_history"
down_revision = "0019_object_fields"
branch_labels = depends_on = None


def upgrade():
    op.add_column("business_events", sa.Column("occurred_at", mysql.DATETIME(fsp=6)))
    op.add_column("business_events", sa.Column("timezone", sa.String(64)))
    op.create_index("ix_object_events", "business_events",
                    ["library_id", "entity_type", "entity_id", "effective_at", "id"])
