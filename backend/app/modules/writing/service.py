"""Document-local drafts and versioned goals, separate from editor recovery."""

from datetime import date
from typing import Literal

from pydantic import Field
from sqlalchemy import delete, select, update

from app.core.errors import require
from app.core.types import Counter, Expected, now, uid
from app.infrastructure.edit import check
from app.modules import features
from app.modules.notes import service as notes
from app.modules.notes.document_parser import Markdown, linked_assets
from app.modules.notes.proofs import note_proof
from .progress import achieve, latest, word_count as word_count
from .schema import drafts, goals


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


def require_enabled(conn, lib):
    require(
        features.setting(conn, lib, "writing_enabled"),
        "FEATURE_DISABLED",
        "Writing disabled",
        403,
    )


def get_note(tx, nid, cmd):
    require_enabled(tx.conn, tx.library)
    return notes.get(tx.conn, tx.lid, nid, body=cmd.action not in ("add", "edit", "delete"))


def read(conn, lib, nid):
    require_enabled(conn, lib)
    lid = lib["id"]
    notes.require_notes(conn, lid, nid)
    goal = latest(conn, lid, nid)
    rows = conn.execute(
        select(drafts)
        .where(drafts.c.library_id == lid, drafts.c.note_id == nid)
        .order_by(drafts.c.created_at.desc(), drafts.c.id.desc())
    ).mappings()
    return goal, rows


def submit(db, tx, n, cmd):
    nid = n["id"]
    proof = note_proof(db, tx.conn, tx.library, notes.public(n))
    check(cmd, proof, cmd.expected_revision)
    action = cmd.action
    remove = action in ("insert", "replace", "delete")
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
        achieve(tx, nid, Markdown(n["markdown"]))
    else:
        if remove or action == "edit":
            cols = [drafts.c.id, drafts.c.revision]
            if action in ("insert", "replace"):
                cols.append(drafts.c.body)
            if action == "replace":
                cols.extend((drafts.c.original, drafts.c.offset))
            draft = tx.conn.execute(select(*cols).where(
                drafts.c.library_id == tx.lid, drafts.c.note_id == nid, drafts.c.id == cmd.draft_id
            )).first()
            require(draft and str(draft.revision) == cmd.draft_revision,
                    "REVISION_CONFLICT", "Reopen draft")
            ident = draft.id
        if remove:
            tx.conn.execute(delete(drafts).where(drafts.c.id == ident))
        else:
            require(
                cmd.body.strip() and not linked_assets(cmd.body),
                "INVALID_INPUT",
                "Enter text without attachment links",
                422,
            )
            values = dict(title=cmd.title.strip(), body=cmd.body)
            if action == "edit":
                tx.conn.execute(
                    update(drafts)
                    .where(drafts.c.id == ident)
                    .values(**values, revision=draft.revision + 1)
                )
            else:
                ident = uid()
                selected = action in ("copy", "cut")
                if selected:
                    require(
                        n["markdown"].startswith(cmd.body, cmd.offset),
                        "SOURCE_CHANGED", "Check selection",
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
        if action in ("insert", "replace", "cut"):
            text, offset = n["markdown"], cmd.offset
            if action == "cut":
                old, new = cmd.body, ""  # Checked before adding the draft.
            else:
                old, new = "", draft.body
                if action == "replace":
                    old = draft.original
                    require(old and offset == draft.offset, "SOURCE_CHANGED", "No original range")
                require(text.startswith(old, offset), "SOURCE_CHANGED", "Check the original range")
            changed = text[:offset] + new + text[offset + len(old) :]
            require(
                linked_assets(text) == linked_assets(changed),
                "INVALID_INPUT",
                "Keep attachment references intact",
                422,
            )
            _, saved = notes.save(tx, n, changed, save_kind="manual", user_edit=True)
            result["note_revision"] = saved["revision"]
    tx.change(
        "writing",
        ident,
        tx.head["last_change_seq"] + 1,
        "delete" if remove else "upsert",
    )
    return dict(result, id=ident)


def deleted(tx, ids):
    for table in (drafts, goals):
        tx.conn.execute(delete(table).where(table.c.library_id == tx.lid, table.c.note_id.in_(ids)))
