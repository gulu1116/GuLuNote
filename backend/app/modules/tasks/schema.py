from sqlalchemy import Date
from app.infrastructure.schema import Boolean, C, COUNT, ID, String, TEXT, TIME, table

tasks = table(
    "tasks",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("remark", TEXT),
    C("next_step", String(512)),
    C("title", String(512), nullable=False),
    C("description", TEXT, nullable=False),
    C("plan_kind", String(16), nullable=False),
    C("plan_start", Date),
    C("due_date", Date),
    C("completed_at", TIME),
    C("revision", COUNT, nullable=False),
    C("created_at", TIME, nullable=False),
    C("updated_at", TIME, nullable=False),
)
task_links = table(
    "task_note_links",
    C("task_id", ID, primary_key=True),
    C("note_id", ID, primary_key=True),
    C("is_broken", Boolean, nullable=False),
)
