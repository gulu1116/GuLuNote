from alembic import op

revision = "0006b"
down_revision = "e9c6870ca5b7"


def upgrade():
    op.execute(
        "ALTER TABLE search_documents ADD FULLTEXT INDEX ix_search_ngram (title_search,body_search) WITH PARSER ngram"
    )


def downgrade():
    op.execute("ALTER TABLE search_documents DROP INDEX ix_search_ngram")
