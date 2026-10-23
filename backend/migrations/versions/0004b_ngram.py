from alembic import op

revision = "0004b"
down_revision = "e2ada47bb7e7"


def upgrade():
    op.execute(
        "ALTER TABLE search_documents ADD FULLTEXT INDEX ix_search_ngram (title_search, body_search) WITH PARSER ngram"
    )


def downgrade():
    op.execute("ALTER TABLE search_documents DROP INDEX ix_search_ngram")
