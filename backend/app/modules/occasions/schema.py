from app.infrastructure.schema import C, ID, COUNT, TIME, Boolean, Date, String, JSON, table

occasions = table(
    "occasions",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("title", String(512), nullable=False),
    C("target_date", Date, nullable=False),
    C("mode", String(16), nullable=False),
    C("recurrence", String(16), nullable=False),
    C("state", String(16), nullable=False),
    C("pinned", Boolean, nullable=False),
    C("bindings", JSON, nullable=False),
    C("revision", COUNT, nullable=False),
    C("updated_at", TIME, nullable=False),
)
