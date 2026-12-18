from app.infrastructure.schema import C, COUNT, Date, ID, Index, String, TEXT, TIME, table

drafts = table(
    "writing_drafts",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("note_id", ID, nullable=False),
    C("title", String(128), nullable=False),
    C("body", TEXT, nullable=False),
    C("original", TEXT),
    C("offset", COUNT),
    C("revision", COUNT, nullable=False),
    C("created_at", TIME, nullable=False),
    Index("ix_writing_drafts", "library_id", "note_id", "created_at"),
)

goals = table(
    "writing_goals",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("note_id", ID, nullable=False),
    C("target", COUNT, nullable=False),
    C("deadline", Date),
    C("achieved", Date),
    C("created_at", TIME, nullable=False),
    Index("ix_writing_goals", "library_id", "note_id", "created_at"),
)
