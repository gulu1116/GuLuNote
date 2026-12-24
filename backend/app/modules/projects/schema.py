from app.infrastructure.schema import C, COUNT, ID, JSON, Date, Index, String, TEXT, TIME, table


def subject(name, *extra):
    return table(
        name,
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        C("title", String(512), nullable=False),
        C("description", TEXT, nullable=False, server_default=None),
        C("next_step", String(512), nullable=False),
        C("status", String(20), nullable=False),
        C("end_date", Date),
        C("revision", COUNT, nullable=False),
        C("updated_at", TIME, nullable=False),
        *extra,
    )


areas = subject("areas")
projects = subject(
    "projects",
    C("parent_id", ID),
    C("start_date", Date),
    C("completed_at", TIME),
    C("milestones", JSON, nullable=False),
    C("origin", JSON),
)
project_links = table(
    "project_links",
    C("library_id", ID, nullable=False),
    C("owner_type", String(16), primary_key=True),
    C("owner_id", ID, primary_key=True),
    C("kind", String(16), primary_key=True),
    C("target_id", ID, primary_key=True),
    C("role", String(16), nullable=False),
    Index("ix_project_target", "library_id", "kind", "target_id"),
)
relations = table(
    "task_relations",
    C("library_id", ID, nullable=False),
    C("task_id", ID, primary_key=True),
    C("kind", String(16), primary_key=True),
    C("target_id", ID, primary_key=True),
    Index("ix_task_relation_target", "library_id", "kind", "target_id"),
)
fields = table(
    "object_fields",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("kind", String(16), nullable=False),
    C("title", String(128), nullable=False),
    C("type", String(16), nullable=False),
    C("revision", COUNT, nullable=False),
)
values = table(
    "object_values",
    C("library_id", ID, nullable=False),
    C("field_id", ID, primary_key=True),
    C("target_id", ID, primary_key=True),
    C("value", JSON, nullable=False),
)
