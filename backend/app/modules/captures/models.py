from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, StrictBool, field_validator

from app.core.types import Command, Counter, Expected


def uuid4(value: str):
    parsed = UUID(value)
    if str(parsed) != value or parsed.version != 4:
        raise ValueError("Expected UUIDv4")
    return value


Id = Annotated[str, AfterValidator(uuid4)]


class Write(Command):
    library_id: str
    authorization_version: Counter


class Modify(Expected):
    library_id: str
    authorization_version: Counter
    edit_token: str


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
