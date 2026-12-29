"""Document-local drafts and versioned goals, separate from editor recovery."""

from datetime import date
import re
from typing import Literal

from pydantic import Field
from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import Counter, Expected, iso, now, uid
from app.infrastructure.edit import check
from app.modules import features
from app.modules.notes import service as notes
from app.modules.notes.document_parser import parse, parser
from app.modules.notes.editing import detail
from app.modules.notes.routes import Save
from app.modules.tasks.dates import Clock
from .schema import drafts, goals


# 与编辑端相同，API 2 等英文编号视作一个词。
WORDS = re.compile(
    r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\uac00-\ud7a3]|[A-Za-zÀ-ÖØ-öø-ÿ]+[0-9]*(?:[ \t]+[0-9]+)?|[0-9]+"
)
URL = re.compile(r"https?://[^\s<>]+", re.I)


def word_count(markdown):
    count = 0
    for token in parser.parse(markdown):
        if token.type != "inline":
            continue
        for part in token.children or []:
            if part.type in ("text", "code_inline"):
                count += len(WORDS.findall(URL.sub(" ", part.content)))
    return count


class Edit(Expected):
    action: Literal["add", "copy", "cut", "edit", "delete", "insert", "replace", "goal"]
    title: str = Field("", max_length=128)
    body: str = Field("", max_length=100000)
    draft_id: str | None = None
    draft_revision: Counter | None = None
    offset: int = Field(0, ge=0)
    goal_id: str | None = None
    target: int | None = Field(None, gt=0, le=100000000, strict=True)
    deadline: date | None = None


def latest(conn, lid, nid):
    return (
        conn.execute(
            select(goals)
            .where(goals.c.library_id == lid, goals.c.note_id == nid)
            .order_by(goals.c.created_at.desc(), goals.c.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )


def achieve(tx, n):
    goal = latest(tx.conn, tx.lid, n["id"])
    if (
        goal
        and not goal["achieved"]
        and features.read(tx.conn, tx.library)[0]["writing_enabled"]["value"]
        and word_count(n["markdown"]) >= goal["target"]
    ):
        tx.conn.execute(
            update(goals)
            .where(goals.c.id == goal["id"])
            .values(achieved=Clock.read(tx.conn, tx.library).today)
        )


def enabled(conn, lib):
    require(
        features.read(conn, lib)[0]["writing_enabled"]["value"],
        "FEATURE_DISABLED",
        "Writing disabled",
        403,
    )


def read(conn, lib, nid):
    enabled(conn, lib)
    lid = lib["id"]
    notes.get(conn, lid, nid)
    goal = latest(conn, lid, nid)
    rows = conn.execute(
        select(drafts)
        .where(drafts.c.library_id == lid, drafts.c.note_id == nid)
        .order_by(drafts.c.created_at.desc(), drafts.c.id.desc())
    ).mappings()
    return dict(
        goal=dict(goal) if goal else None,
        drafts=[
            dict(r, created_at=iso(r["created_at"]), revision=str(r["revision"])) for r in rows
        ],
    )


def submit(db, tx, nid, cmd):
    n = detail(db, tx.conn, tx.library, nid)
    check(cmd, n, cmd.expected_revision)
    action = cmd.action
    text = n["markdown"]
    result = {}
    if action == "goal":
        previous = latest(tx.conn, tx.lid, nid)
        require(
            cmd.goal_id == (previous["id"] if previous else None),
            "REVISION_CONFLICT",
            "Goal changed",
        )
        require(
            cmd.target and (not cmd.deadline or cmd.deadline.year >= 1000),
            "INVALID_INPUT",
            "Check goal",
            422,
        )
        ident = uid()
        tx.conn.execute(
            goals.insert().values(
                id=ident,
                library_id=tx.lid,
                note_id=nid,
                target=cmd.target,
                deadline=cmd.deadline,
                created_at=now(),
            )
        )
        achieve(tx, n)
    else:
        draft = None
        if action in ("insert", "replace", "delete", "edit"):
            draft = (
                tx.conn.execute(
                    select(drafts).where(
                        drafts.c.library_id == tx.lid,
                        drafts.c.note_id == nid,
                        drafts.c.id == cmd.draft_id,
                    )
                )
                .mappings()
                .first()
            )
            require(
                draft and str(draft["revision"]) == cmd.draft_revision,
                "REVISION_CONFLICT",
                "Reopen draft",
            )
        if action in ("add", "copy", "cut", "edit"):
            require(
                cmd.body.strip() and not parse(cmd.body).asset_ids,
                "INVALID_INPUT",
                "Enter text without attachment links",
                422,
            )
            values = dict(title=cmd.title.strip(), body=cmd.body)
            if draft:
                ident = draft["id"]
                tx.conn.execute(
                    update(drafts)
                    .where(drafts.c.id == ident)
                    .values(**values, revision=draft["revision"] + 1)
                )
            else:
                ident = uid()
                selected = action in ("copy", "cut")
                if selected:
                    require(
                        text.startswith(cmd.body, cmd.offset), "SOURCE_CHANGED", "Check selection"
                    )
                tx.conn.execute(
                    drafts.insert().values(
                        id=ident,
                        library_id=tx.lid,
                        note_id=nid,
                        **values,
                        original=cmd.body if selected else None,
                        offset=cmd.offset if selected else None,
                        revision=1,
                        created_at=now(),
                    )
                )
        else:
            ident = draft["id"]
            tx.conn.execute(delete(drafts).where(drafts.c.id == ident))
        if action in ("insert", "replace", "cut"):
            offset = cmd.offset
            old = cmd.body if action == "cut" else ""
            new = "" if action == "cut" else draft["body"]
            if action == "replace":
                old = draft["original"]
                require(old and offset == draft["offset"], "SOURCE_CHANGED", "No original range")
            require(text.startswith(old, offset), "SOURCE_CHANGED", "Check the original range")
            changed = text[:offset] + new + text[offset + len(old) :]
            require(
                parse(text).asset_ids == parse(changed).asset_ids,
                "INVALID_INPUT",
                "Keep attachment references intact",
                422,
            )
            saved = notes.save(
                tx,
                nid,
                Save(
                    operation_id=cmd.operation_id,
                    library_epoch=tx.epoch,
                    writer_id=cmd.operation_id,
                    client_seq="1",
                    base_revision=cmd.expected_revision,
                    save_kind="manual",
                    title=n["title"],
                    markdown=changed,
                ),
                user_edit=True,
            )
            result["note_revision"] = saved["revision"]
    tx.change(
        "writing",
        ident,
        tx.head["last_change_seq"] + 1,
        "delete" if action in ("insert", "replace", "delete") else "upsert",
    )
    return dict(result, id=ident)


def deleted(tx, nid):
    for table in (drafts, goals):
        tx.conn.execute(delete(table).where(table.c.library_id == tx.lid, table.c.note_id == nid))
