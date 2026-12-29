from datetime import date
from typing import Literal

from pydantic import Field, StrictInt

from app.core.types import Command, Counter, Input


class Confirmed(Command):
    expected_provider_revision: Counter | None = None
    expires: StrictInt | None = None
    confirmation: str | None = None


class Question(Confirmed):
    mode: Literal["basic", "agent"] | None = None
    question: str = Field(min_length=1, max_length=20000)
    scope: dict = Field(default_factory=lambda: {"kind": "all"})
    provider_id: str
    session_id: str | None = None
    selection: dict | None = None
    target_note_id: str | None = None
    target_revision: Counter | None = None
    workflow: Literal["general", "compare", "decisions", "weekly", "project", "study", "rewrite", "collection"] = "general"


class Analysis(Confirmed):
    mode: Literal["basic", "agent"] = "basic"
    note_id: str
    source_revision: Counter
    provider_id: str
    requested_outputs: list[str] = ["summary", "keywords", "tags", "folder"]


class ApplySelection(Input):
    manual_selection: bool = False
    target_path: list[str] | None = None
    source_revision: Counter
    tree_revision: Counter
    content_hash: str
    folder_id: str | None = None
    tag_ids: list[str] = []
    tag_names: list[str] = Field(default_factory=list, max_length=30)
    new_folder_proposal: dict | None = None


class ActionInput(Input):
    kind: Literal["task", "note"]
    item_index: int = Field(default=0, ge=0, le=19)
    title: str = Field(default="", max_length=512)
    body: str | None = Field(default=None, max_length=100000)
    folder_id: str | None = None
    plan_date: date | None = None
    due_date: date | None = None


BATCH_LIMIT = 20


class BatchSelection(Input):
    note_ids: list[str] = Field(min_length=1, max_length=BATCH_LIMIT)
    provider_id: str
    mode: Literal["basic", "agent"] = "basic"
