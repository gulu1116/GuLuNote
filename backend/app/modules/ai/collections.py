"""Whitelisted saved queries shared by collection previews, knowledge cards and restore."""

from datetime import timedelta
from typing import Literal

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import exists, select

from app.core.types import Command, Counter, Input, now
from app.modules.catalog.schema import folders, sections, tags, note_tags, closure
from app.modules.catalog.queries import folder
from app.modules.notes.schema import notes
from app.modules.notes.read import active_headers, require_available, with_folder_status
from app.modules.tasks.schema import tasks, task_links


class Filters(Input):
    section: Literal["work", "study", "life", "inbox"] | None = None
    folder_id: str | None = None
    tag: str | None = Field(default=None, max_length=128)
    days: StrictInt | None = Field(default=None, ge=1, le=3650)
    pending_task: StrictBool | None = None

    def check_folder(self, conn, lid):
        if self.folder_id:
            folder(conn, lid, self.folder_id)


class Save(Command):
    id: str | None = None
    expected_revision: Counter = "0"
    name: str = Field(min_length=1, max_length=128)
    filters: Filters


class Preview(Command):
    filters: Filters


def member_ids(conn, lid, filters, *, at=None, verify_members=False):
    q = query(conn, lid, Filters.model_validate(filters), at=at)
    if not verify_members:
        yield from conn.scalars(q.with_only_columns(notes.c.id))
        return
    # Project cards must reject the entire scope even for a single orphaned note.
    members = with_folder_status(q.with_only_columns(notes.c.id, notes.c.state), lid)
    with conn.execute(members.execution_options(yield_per=256)) as rows:
        for row in rows.mappings():
            require_available(row)
            yield row["id"]


def query(conn, lid, f: Filters, *, at=None):
    f.check_folder(conn, lid)
    q = active_headers(lid)
    if f.section:
        q = q.where(
            notes.c.folder_id.in_(
                select(folders.c.id)
                .join(sections, sections.c.id == folders.c.section_id)
                .where(sections.c.code == f.section)
            )
        )
    if f.folder_id:
        q = q.where(
            notes.c.folder_id.in_(
                select(closure.c.descendant_id).where(closure.c.ancestor_id == f.folder_id)
            )
        )
    if f.tag:
        q = q.where(
            notes.c.id.in_(
                select(note_tags.c.note_id)
                .join(tags, tags.c.id == note_tags.c.tag_id)
                .where(tags.c.library_id == lid, tags.c.name == f.tag)
            )
        )
    if f.days:
        q = q.where(notes.c.updated_at >= (at or now()) - timedelta(days=f.days))
    if f.pending_task is not None:
        pending = exists(
            select(tasks.c.id)
            .join(task_links, task_links.c.task_id == tasks.c.id)
            .where(
                tasks.c.library_id == lid,
                tasks.c.completed_at.is_(None),
                task_links.c.note_id == notes.c.id,
                task_links.c.is_broken.is_(False),
            )
        )
        q = q.where(pending if f.pending_task else ~pending)
    return q
