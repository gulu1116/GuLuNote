from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field, StrictBool, field_validator

from app.core.types import Counter, Id, Write


class Modify(Write):
    edit_token: str
    expected_revision: Counter


class Create(Write):
    capture_id: Id
    captured_at: AwareDatetime
    timezone: str = Field(min_length=1, max_length=64)
    day_key: date
    markdown: str = Field(default="", max_length=20000)
    asset_ids: list[Id] = []
    source: Id | None = None
    timeline_only: StrictBool = False

    @field_validator("captured_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("Expected ISO timestamp with offset")
        return value


class Attach(Modify):
    repair: Literal["repair", "replace", "detach"] | None = None


class Patch(Modify):
    markdown: str | None = Field(default=None, max_length=20000)
    processed: StrictBool | None = None
    captured_at: AwareDatetime | None = None
    preview_token: str | None = None

    @field_validator("captured_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        return Create.timestamp(value)
