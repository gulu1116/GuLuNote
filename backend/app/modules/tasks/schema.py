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
    C("status", String(16), nullable=False, server_default="Todo"),
    C("priority", String(16), nullable=False, server_default="normal"),
    C("task_type", String(16), nullable=False, server_default="todo"),
    C("start_date", Date),
    C("start_utc", TIME),
    C("start_timezone", String(64)),
    C("end_utc", TIME),
    C("end_timezone", String(64)),
    C("previous_status", String(16)),
    C("promoted_project_id", ID),
    C("cancelled_at", TIME),
    C("cancel_reason", TEXT),
    C("trashed_at", TIME),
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
