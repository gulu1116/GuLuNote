"""Keep source timestamps with the exact evidence snapshot used for decisions."""

from alembic import op
import sqlalchemy as sa

revision = "0014_evidence"
down_revision = "0013_sources"
branch_labels = depends_on = None


def upgrade():
    op.add_column("ai_citations", sa.Column("metadata_json", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("ai_citations", "metadata_json")
