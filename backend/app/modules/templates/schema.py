from app.infrastructure.schema import C, COUNT, ID, JSON, String, TEXT, TIME, table

templates = table(
    "templates",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("title", String(512), nullable=False),
    C("kind", String(16), nullable=False),
    C("body", TEXT, nullable=False),
    C("steps", JSON, nullable=False),
    C("folder_id", ID),
    C("revision", COUNT, nullable=False),
    C("updated_at", TIME, nullable=False),
)
