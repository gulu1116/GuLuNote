"""Manual collection, reading and delivery. No URL is fetched."""

from datetime import date
from typing import Literal
from urllib.parse import parse_qsl, urlsplit
from pydantic import Field
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import Command, Counter, Expected, digest, now, uid
from app.modules.assets.schema import assets, refs
from app.modules.notes import service as notes
from app.modules.notes.document_parser import parse
from app.modules.notes.routes import New
from app.modules.projects.schema import areas, project_links, projects
from app.modules.tasks.service import find
from .schema import clips, outcomes


class Clip(Command):
    title: str = Field(default="", max_length=512)
    url: str = Field(default="", max_length=4096)
    excerpt: str = Field(default="", max_length=100000)
    annotation: str = Field(default="", max_length=100000)
    author: str = Field(default="", max_length=255)
    published: date | None = None
    media: Literal["播客", "视频", "书籍", "帖子", "文章", "网页", "其他音频", "文件", "其他"] = (
        "网页"
    )
    tags: list[str] = Field(default_factory=list, max_length=50)
    asset_id: str | None = None
    note_id: str | None = None
    project_id: str | None = None
    area_id: str | None = None
    force: bool = False


class Reading(Expected):
    action: Literal[
        "read",
        "undo",
        "unread",
        "reading",
        "progress",
        "archive",
        "restore",
        "append",
        "extract",
        "edit",
    ]
    progress: str = Field(default="", max_length=64)
    excerpt: str = Field(default="", max_length=100000)
    annotation: str = Field(default="", max_length=100000)
    title: str = Field(default="", max_length=512)
    folder_id: str | None = None


class Outcome(Command):
    title: str = Field(min_length=1, max_length=512)
    kind: Literal["fixed", "live", "text", "url", "file"]
    content: str = Field(default="", max_length=100000)
    project_id: str | None = None
    task_id: str | None = None
    note_id: str | None = None
    note_revision: Counter | None = None
    asset_id: str | None = None
    delivered: date
    version_note: str = Field(default="", max_length=512)
    is_primary: bool = False


def address(url):
    try:
        parsed = urlsplit(url)
        scheme, host, port = parsed.scheme, parsed.hostname, parsed.port
    except ValueError:
        require(False, "INVALID_INPUT", "Invalid URL", 422)
    require(
        scheme in ("http", "https")
        and host
        and parsed.username is None
        and not any(ch.isspace() or ch == "\\" for ch in url),
        "INVALID_INPUT",
        "Invalid URL",
        422,
    )
    if port == {"http": 80, "https": 443}[scheme]:
        port = None
    params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "msclkid"}
    ]
    return (host + parsed.path)[:512], digest(
        [scheme, host, port, parsed.path or "/", params, parsed.fragment]
    )


def attach(tx, kind, target, project_id, area_id=None):
    for owner, table, oid in [("project", projects, project_id), ("area", areas, area_id)]:
        if not oid:
            continue
        row = (
            tx.conn.execute(select(table).where(table.c.id == oid, table.c.library_id == tx.lid))
            .mappings()
            .first()
        )
        require(
            row and row["status"] not in {"Archived", "Done", "Cancelled"},
            "NOT_FOUND",
            "Unavailable owner",
            404,
        )
        tx.conn.execute(
            project_links.insert().values(
                library_id=tx.lid,
                owner_type=owner,
                owner_id=oid,
                kind=kind,
                target_id=target,
                role="member",
            )
        )
        tx.conn.execute(
            update(table)
            .where(table.c.id == oid)
            .values(revision=table.c.revision + 1, updated_at=now())
        )
        tx.change(owner, oid, row["revision"] + 1)


def asset(tx, aid):
    row = (
        tx.conn.execute(
            select(assets).where(
                assets.c.library_id == tx.lid, assets.c.id == aid, assets.c.state == "ready"
            )
        )
        .mappings()
        .first()
    )
    require(row and row["owner_note_id"], "NOT_FOUND", "Missing file", 404)
    notes.get(tx.conn, tx.lid, row["owner_note_id"])
    return row


def protect(tx, kind, target, ids):
    for aid in ids:
        tx.conn.execute(refs.insert().values(asset_id=aid, ref_kind=kind, ref_owner_id=target))


def created(tx, table, entity_type, ident, **data):
    tx.conn.execute(
        table.insert().values(id=ident, library_id=tx.lid, created_at=now(), revision=1, **data)
    )
    tx.event(entity_type, ident, "create", None, 1)
    tx.change(entity_type, ident, 1)
    return {"id": ident, "revision": "1"}


def create_clip(tx, cmd):
    title, key = "", None
    require(
        sum(bool(x) for x in (cmd.url.strip(), cmd.asset_id, cmd.note_id)) <= 1,
        "INVALID_INPUT",
        "Choose one source",
        422,
    )
    if cmd.url.strip():
        title, key = address(cmd.url.strip())
    elif cmd.asset_id:
        file = asset(tx, cmd.asset_id)
        title, key = file["original_name"], digest(["file", file["sha256"]])
    elif cmd.note_id:
        note = notes.get(tx.conn, tx.lid, cmd.note_id)
        title, key = note["title"], digest(["note", note["id"]])
    else:
        title = cmd.excerpt.strip()[:80]
    require(title, "INVALID_INPUT", "Add a source or text", 422)
    name = cmd.title.strip() or title
    if not cmd.force:
        match = (clips.c.duplicate_key == key) if key else (clips.c.title == name)
        existing = tx.conn.scalar(select(clips.c.id).where(clips.c.library_id == tx.lid, match))
        if existing:
            return {"duplicate": existing}
    ident = uid()
    attach(tx, "clip", ident, cmd.project_id, cmd.area_id)
    if cmd.asset_id:
        protect(tx, "clip", ident, [cmd.asset_id])
    return created(
        tx,
        clips,
        "clip",
        ident,
        title=name,
        url=cmd.url.strip(),
        duplicate_key=key,
        media=cmd.media,
        note_id=cmd.note_id,
        asset_id=cmd.asset_id,
        author=cmd.author,
        published=cmd.published,
        tags=list(dict.fromkeys(t.strip() for t in cmd.tags if t.strip())),
        excerpt=cmd.excerpt,
        annotation=cmd.annotation,
        derived=[],
        archived=False,
        status="unread",
        progress="",
    )


def current(tx, table, ident, cmd):
    row = (
        tx.conn.execute(select(table).where(table.c.id == ident, table.c.library_id == tx.lid))
        .mappings()
        .first()
    )
    require(row, "NOT_FOUND", "Entry not found", 404)
    require(
        str(row["revision"]) == cmd.expected_revision, "REVISION_CONFLICT", "Refresh before editing"
    )
    return row


def change_clip(tx, ident, cmd):
    row = current(tx, clips, ident, cmd)
    values = {"revision": row["revision"] + 1}
    result = {"id": ident, "revision": str(values["revision"])}
    action = cmd.action
    if action == "read":
        require(row["status"] != "read", "REVISION_CONFLICT", "Already read")
        values.update(status="read", read_at=now(), previous_status=row["status"])
    elif action in ("undo", "unread"):
        require(action != "undo" or row["previous_status"], "REVISION_CONFLICT", "Nothing to undo")
        values.update(
            status=row["previous_status"] if action == "undo" else "unread",
            read_at=None,
            previous_status=None,
        )
    elif action == "reading":
        values.update(status="reading", read_at=None, previous_status=None)
    elif action == "progress":
        progress = cmd.progress.strip()
        if progress.endswith("%"):
            value = progress[:-1]
            require(
                value.isdecimal() and int(value) <= 100, "INVALID_INPUT", "Invalid percentage", 422
            )
        require(progress and row["status"] != "read", "INVALID_INPUT", "Check progress", 422)
        values.update(status="reading", progress=progress)
    elif action in ("archive", "restore"):
        values.update(archived=action == "archive")
    elif action == "append":
        require(cmd.excerpt.strip(), "INVALID_INPUT", "Add excerpt", 422)
        values.update(excerpt=(row["excerpt"] + "\n\n" + cmd.excerpt).strip())
    elif action == "edit":
        require(cmd.title.strip(), "INVALID_INPUT", "Add a title", 422)
        values.update(title=cmd.title.strip(), excerpt=cmd.excerpt, annotation=cmd.annotation)
    else:
        source = " · ".join(
            filter(None, [row["title"], row["author"], row["progress"], row["url"]])
        )
        body = "\n\n".join(filter(None, [cmd.excerpt, cmd.annotation, f"来源：{source}"]))
        note = notes.create(
            tx,
            New(
                operation_id=cmd.operation_id,
                library_epoch=tx.epoch,
                folder_id=cmd.folder_id,
                title=cmd.title.strip() or row["title"],
                markdown=body,
            ),
        )
        values.update(derived=[*row["derived"], note["id"]])
        result["note_id"] = note["id"]
    tx.conn.execute(update(clips).where(clips.c.id == ident).values(**values))
    tx.event("clip", ident, action, row["revision"], values["revision"])
    tx.change("clip", ident, values["revision"])
    return result


def deliver(tx, cmd):
    require(
        cmd.title.strip() and (cmd.project_id or cmd.task_id),
        "INVALID_INPUT",
        "Select project or task",
        422,
    )
    if cmd.task_id:
        require(
            not find(tx.conn, tx.lid, cmd.task_id)["trashed_at"], "NOT_FOUND", "Inactive task", 404
        )
    ident = uid()
    attach(tx, "delivery", ident, cmd.project_id)
    content, ids = "", []
    revision = None
    if cmd.kind in ("fixed", "live"):
        n = notes.get(tx.conn, tx.lid, cmd.note_id)
        revision = n["revision"]
        require(
            str(revision) == cmd.note_revision, "REVISION_CONFLICT", "Reopen the note and confirm"
        )
        if cmd.kind == "fixed":
            content = n["markdown"]
            ids = sorted(parse(content).asset_ids)
            for aid in ids:
                require(
                    asset(tx, aid)["owner_note_id"] == n["id"],
                    "NOT_FOUND",
                    "Check source file",
                    404,
                )
    elif cmd.kind == "file":
        ids = [asset(tx, cmd.asset_id)["id"]]
    else:
        content = cmd.content.strip()
        require(content, "INVALID_INPUT", "Add content", 422)
        if cmd.kind == "url":
            address(content)
    protect(tx, "delivery", ident, ids)
    if cmd.is_primary:
        match = (outcomes.c.project_id == cmd.project_id) & (outcomes.c.task_id == cmd.task_id)
        tx.conn.execute(
            update(outcomes)
            .where(outcomes.c.library_id == tx.lid, match, outcomes.c.is_primary)
            .values(is_primary=False, revision=outcomes.c.revision + 1)
        )
    return created(
        tx,
        outcomes,
        "delivery",
        ident,
        title=cmd.title.strip(),
        kind=cmd.kind,
        task_id=cmd.task_id,
        project_id=cmd.project_id,
        note_id=cmd.note_id if revision else None,
        note_revision=revision,
        asset_ids=ids,
        content=content,
        version_note=cmd.version_note,
        delivered=cmd.delivered,
        is_primary=cmd.is_primary,
    )
