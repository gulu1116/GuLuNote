from app.infrastructure.schema import (
    Boolean,
    C,
    CHAR,
    COUNT,
    ID,
    Integer,
    String,
    TEXT,
    TIME,
    UniqueConstraint,
    table,
)

sections = table(
    "sections",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("code", String(16), nullable=False),
    C("root_folder_id", ID, nullable=False),
    UniqueConstraint("library_id", "code"),
)
folders = table(
    "folders",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("parent_id", ID),
    C("section_id", ID, nullable=False),
    C("name", String(255), nullable=False),
    C("name_key", TEXT, nullable=False),
    C("name_key_hash", CHAR(64), nullable=False),
    C("is_root", Boolean, nullable=False),
    C("state", String(16), nullable=False),
    C("trashed_at", TIME),
    C("trash_group_id", ID),
    C("revision", COUNT, nullable=False),
    UniqueConstraint("library_id", "parent_id", "name_key_hash"),
)
closure = table(
    "folder_closure",
    C("library_id", ID, primary_key=True),
    C("ancestor_id", ID, primary_key=True),
    C("descendant_id", ID, primary_key=True),
    C("depth", Integer, nullable=False),
)
tags = table(
    "tags",
    C("id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
    C("name", String(128), nullable=False),
    C("name_key", TEXT, nullable=False),
    C("name_key_hash", CHAR(64), nullable=False),
    C("revision", COUNT, nullable=False),
    UniqueConstraint("library_id", "name_key_hash"),
)
note_tags = table(
    "note_tags",
    C("note_id", ID, primary_key=True),
    C("tag_id", ID, primary_key=True),
    C("library_id", ID, nullable=False),
)
