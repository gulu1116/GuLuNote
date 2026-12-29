from datetime import date
from typing import Literal

from pydantic import Field

from app.core.types import Input
from app.modules.reminders.service import Rule


class Timing(Input):
    reminders: list[Rule] | None = Field(default=None, max_length=12)
    reminder_ids: list[str] = Field(default_factory=list, max_length=12)
    start_at: str | None = None
    end_at: str | None = None
    status: Literal["Todo", "Doing"] | None = None
    task_type: Literal["todo", "schedule"] = "todo"
    priority: Literal["low", "normal", "high"] = "normal"


class TaskDraft(Timing):
    title: str = Field(max_length=512)
    description: str = ""
    plan_kind: Literal["none", "day", "week", "month", "year"] = "none"
    plan_start: date | None = None
    due_date: date | None = None
    note_ids: list[str] = []
