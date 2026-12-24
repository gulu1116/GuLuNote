"""Shared definitions for built-in object properties."""
from typing import Literal, get_args
from pydantic import Field
from app.core.types import Input

NoteType = Literal["Log", "Ask", "Exp", "How", "Idea", "Ref"]


class TextFields(Input):
    remark: str | None = Field(default=None, max_length=4096)
    next_step: str | None = Field(default=None, max_length=512)


TASK_FIELDS = {
    key: dict(type="text", nullable=True, editable=True, max_length=field.metadata[0].max_length)
    for key, field in TextFields.model_fields.items()
}
NOTE_FIELDS = {
    "note_type": dict(type="enum", nullable=True, editable=True, options=list(get_args(NoteType))),
    **TASK_FIELDS,
}
