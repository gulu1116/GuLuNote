from typing import Literal
from pydantic import Field
from sqlalchemy import delete, select
from app.core.errors import require
from app.core.types import Command, Input, uid
from app.modules.ai.schema import collections
from app.modules.notes import service as notes
from app.modules.projects.schema import areas, projects
from .schema import clips, favorite_groups as groups, favorite_members as members, saved_views
from .service import created, current


class Filters(Input):
    kind: Literal["task", "note", "project", "area", "clip"]
    layout: Literal["list", "board", "table", "calendar"]
    project: str = ""
    area: str = ""
    status: Literal["", "open", "Doing", "Todo", "Done", "unread", "read"] = ""
    query: str = Field(default="", max_length=512)
    collection: str = ""


class View(Command):
    title: str = Field(min_length=1, max_length=128)
    filters: Filters


class Group(Command):
    title: str = Field(min_length=1, max_length=128)


class Star(Command):
    kind: Literal["note", "project", "clip", "view"]
    target_id: str
    group_id: str | None = None
    previous_group: str | None = None
    remove: bool = False


def exists(tx, table, ident):
    require(
        tx.conn.scalar(select(table.c.id).where(table.c.id == ident, table.c.library_id == tx.lid)),
        "NOT_FOUND",
        "Check source",
        404,
    )


def save_view(tx, cmd):
    require(cmd.title.strip(), "INVALID_INPUT", "Name required", 422)
    for table, ident in [
        (projects, cmd.filters.project),
        (areas, cmd.filters.area),
        (collections, cmd.filters.collection),
    ]:
        if ident:
            exists(tx, table, ident)
    return created(
        tx, saved_views, "view", uid(), title=cmd.title.strip(), filters=cmd.filters.model_dump()
    )


def create_group(tx, cmd):
    title = cmd.title.strip()
    require(title, "INVALID_INPUT", "Name required", 422)
    require(
        not tx.conn.scalar(
            select(groups.c.id).where(groups.c.library_id == tx.lid, groups.c.title == title)
        ),
        "DUPLICATE_NAME",
        "Group already exists",
    )
    return created(tx, groups, "favorite_group", uid(), title=title)


def remove(tx, table, ident, cmd):
    row = current(tx, table, ident, cmd)
    if table is groups:
        tx.conn.execute(
            delete(members).where(
                members.c.library_id == tx.lid,
                members.c.group_id == ident,
                members.c.kind == "note",
            )
        )
        tx.conn.execute(
            members.update()
            .where(members.c.library_id == tx.lid, members.c.group_id == ident)
            .values(group_id=None)
        )
        kind = "favorite_group"
    else:
        tx.conn.execute(
            delete(members).where(
                members.c.library_id == tx.lid,
                members.c.kind == "view",
                members.c.target_id == ident,
            )
        )
        kind = "view"
    tx.conn.execute(delete(table).where(table.c.id == ident))
    tx.event(kind, ident, "delete", row["revision"], None)
    tx.change(kind, ident, row["revision"] + 1, "delete")
    return {"deleted": True}


def star(tx, cmd):
    if cmd.kind == "note":
        note = notes.get(tx.conn, tx.lid, cmd.target_id)
        require(note["is_favorite"] and not cmd.remove, "INVALID_INPUT", "Favorite required", 422)
    else:
        exists(
            tx, {"project": projects, "view": saved_views, "clip": clips}[cmd.kind], cmd.target_id
        )
    if cmd.group_id:
        exists(tx, groups, cmd.group_id)
    key = dict(library_id=tx.lid, kind=cmd.kind, target_id=cmd.target_id)
    where = (
        (members.c.library_id == tx.lid)
        & (members.c.kind == cmd.kind)
        & (members.c.target_id == cmd.target_id)
    )
    previous = tx.conn.scalar(select(members.c.group_id).where(where))
    require(previous == cmd.previous_group, "REVISION_CONFLICT", "Refresh favorites")
    tx.conn.execute(delete(members).where(where))
    if not cmd.remove and (cmd.group_id or cmd.kind != "note"):
        tx.conn.execute(members.insert().values(**key, group_id=cmd.group_id))
    return {"id": cmd.target_id}
