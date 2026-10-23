from app.infrastructure.schema import C, CHAR, COUNT, ID, Index, Integer, String, TEXT, table

documents = table(
    "search_documents",
    C("note_id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("title_search", TEXT, nullable=False),
    C("body_search", TEXT, nullable=False),
    C("source_revision", COUNT, nullable=False),
    C("content_hash", CHAR(64), nullable=False),
    C("parser_version", String(16), nullable=False),
)
blocks = table(
    "search_blocks",
    C("note_id", ID, primary_key=True),
    C("block_no", Integer, primary_key=True),
    C("anchor", String(128), nullable=False),
    C("raw_excerpt", TEXT, nullable=False),
    C("source_start", Integer, nullable=False),
    C("source_end", Integer, nullable=False),
)
Index(
    "ix_search_ngram",
    documents.c.title_search,
    documents.c.body_search,
    mysql_prefix="FULLTEXT",
    mysql_with_parser="ngram",
)
