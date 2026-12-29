from pydantic import Field

from app.core.types import Counter, Expected
from app.modules.properties import NoteType, TextFields


class Metadata(Expected, TextFields):
    note_type: NoteType | None = None
    title: str | None = Field(default=None, max_length=512)
    target_folder_id: str | None = None
    expected_tree_revision: Counter | None = None
    add_tag_ids: list[str] = []
    remove_tag_ids: list[str] = []
    new_tag_names: list[str] = []
