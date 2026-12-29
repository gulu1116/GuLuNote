from datetime import date
from typing import Literal

from pydantic import Field

from app.core.types import Input


class ProjectChange(Input):
    action: Literal[
        "create",
        "edit",
        "link",
        "milestone",
        "status",
        "upgrade",
        "undo",
        "relation",
        "complete",
        "field",
        "value",
    ]
    owner_type: Literal["project", "area"] = "project"
    id: str | None = None
    title: str = Field("", max_length=512)
    description: str = Field("", max_length=65536)
    next_step: str = Field("", max_length=512)
    start_date: date | None = None
    end_date: date | None = None
    status: str | None = None
    parent_id: str | None = None
    area_id: str | None = None
    card_id: str | None = None
    target_id: str | None = None
    kind: Literal["project", "area", "note", "task", "card", "clip", "delivery"] = "task"
    role: Literal["member", "reference"] = "member"
    relation: Literal["parent", "wait"] = "parent"
    transfer: bool = False
    remove: bool = False
    keep: bool = False
    reason: str | None = Field(None, max_length=4096)
    child_actions: dict[str, Literal["move", "detach"]] = {}
    field_type: Literal["text", "number", "boolean"] = "text"
    value: str | float | bool | None = None
