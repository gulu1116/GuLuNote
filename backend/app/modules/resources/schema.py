from app.infrastructure.schema import (
    Boolean, C, CHAR, COUNT, Date, ID, Index, JSON, String, TEXT, TIME, UniqueConstraint, table,
)


def resource(name, *columns):
    return table(
        name,
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("title", String(512), nullable=False),
        C("created_at", TIME, nullable=False),
        C("revision", COUNT, nullable=False),
        *columns,
    )


clips = resource(
    "clips",
    C("url", TEXT, nullable=False),
    C("duplicate_key", CHAR(64)),
    C("media", String(32), nullable=False),
    C("note_id", ID),
    C("asset_id", ID),
    C("author", String(255), nullable=False),
    C("published", Date),
    C("tags", JSON, nullable=False),
    C("excerpt", TEXT, nullable=False),
    C("annotation", TEXT, nullable=False),
    C("derived", JSON, nullable=False),
    C("archived", Boolean, nullable=False),
    C("status", String(16), nullable=False),
    C("progress", String(64), nullable=False),
    C("previous_status", String(16)),
    C("read_at", TIME),
    Index("ix_clip_source", "library_id", "duplicate_key"),
)

outcomes = resource(
    "outcomes",
    C("project_id", ID),
    C("task_id", ID),
    C("kind", String(16), nullable=False),
    C("content", TEXT, nullable=False),
    C("note_id", ID),
    C("note_revision", COUNT),
    C("asset_ids", JSON, nullable=False),
    C("version_note", String(512), nullable=False),
    C("delivered", Date, nullable=False),
    C("is_primary", Boolean, nullable=False),
)

saved_views = resource("saved_views", C("filters", JSON, nullable=False))
favorite_groups = resource("favorite_groups", UniqueConstraint("library_id", "title"))
favorite_members = table(
    "favorite_members",
    C("library_id", ID, primary_key=True),
    C("kind", String(16), primary_key=True),
    C("target_id", ID, primary_key=True),
    C("group_id", ID),
)
